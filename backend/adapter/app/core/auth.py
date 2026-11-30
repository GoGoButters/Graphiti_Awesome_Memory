"""
Authentication.

* Admin (web UI): password only. Until a password is set, the instance is in
  setup mode: a one-time setup token is printed to the container log and is
  required to set the first password (it expires after SETUP_TOKEN_MINUTES;
  a fresh one is printed when the UI asks for it again). Sessions are JWTs
  signed with a secret generated on first start and kept in Neo4j.
* Profiles (agents): one key per profile, sent as ``Authorization: Bearer``
  or ``X-API-KEY``. The key decides which memories the caller can use.
* Legacy: the old global ADAPTER_API_KEY still opens the pre-profile
  /memory/* API while clients migrate. Empty = off.
"""
import hmac
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import jwt
from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings
from app.services.platform import store

logger = logging.getLogger(__name__)

api_key_header = APIKeyHeader(name="X-API-KEY", auto_error=False)
bearer = HTTPBearer(auto_error=False)

_state: Dict[str, Any] = {"jwt_secret": None, "password_set": None, "setup_token": None, "setup_expires": 0.0}
_login_failures: Dict[str, List[float]] = {}


# ---------------------------------------------------------------- admin ---

async def init_admin() -> None:
    """Load the JWT secret (create it on first start) and the setup state."""
    cfg = await store.get_config()
    secret = cfg.get("jwt_secret")
    if not secret:
        secret = secrets.token_urlsafe(48)
        await store.update_config(jwt_secret=secret)
    _state["jwt_secret"] = secret
    _state["password_set"] = bool(cfg.get("password_hash"))
    if not _state["password_set"]:
        issue_setup_token()


def issue_setup_token() -> None:
    token = secrets.token_urlsafe(18)
    _state["setup_token"] = token
    _state["setup_expires"] = time.time() + settings.SETUP_TOKEN_MINUTES * 60
    bar = "=" * 64
    logger.warning(
        f"\n{bar}\n  SETUP TOKEN: {token}\n"
        f"  Open the web UI and enter it to set the admin password.\n"
        f"  Valid for {settings.SETUP_TOKEN_MINUTES} minutes.\n{bar}"
    )


def needs_setup() -> bool:
    return not _state["password_set"]


def setup_token_valid(token: str) -> bool:
    if _state["setup_token"] and time.time() > _state["setup_expires"]:
        _state["setup_token"] = None
    if not _state["setup_token"]:
        # Expired: print a new one so the admin can read it from the log
        issue_setup_token()
        return False
    return hmac.compare_digest(token or "", _state["setup_token"])


def mark_password_set() -> None:
    _state["password_set"] = True
    _state["setup_token"] = None


def check_login_rate(ip: str) -> None:
    now = time.time()
    recent = [t for t in _login_failures.get(ip, []) if now - t < 60]
    _login_failures[ip] = recent
    if len(recent) >= 5:
        raise HTTPException(status_code=429, detail="Слишком много попыток, подождите минуту")


def record_login_failure(ip: str) -> None:
    _login_failures.setdefault(ip, []).append(time.time())


def create_access_token(data: Optional[dict] = None) -> str:
    payload = dict(data or {"sub": "admin"})
    payload["exp"] = datetime.now(timezone.utc) + timedelta(days=7)
    return jwt.encode(payload, _state["jwt_secret"], algorithm="HS256")


async def verify_jwt(credentials: Optional[HTTPAuthorizationCredentials] = Security(bearer)) -> str:
    if not credentials or not _state["jwt_secret"]:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(credentials.credentials, _state["jwt_secret"], algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    if payload.get("sub") != "admin":
        raise HTTPException(status_code=401, detail="Invalid token")
    return "admin"


# ------------------------------------------------------------- profiles ---

@dataclass
class ProfileContext:
    """What a profile key can reach: its own memory and, for a parent, its children."""

    profile: Dict[str, Any]
    children: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.profile["id"]

    @property
    def group_id(self) -> str:
        return self.profile["group_id"]

    @property
    def profiles(self) -> List[Dict[str, Any]]:
        return [self.profile] + self.children

    @property
    def groups(self) -> List[str]:
        return [p["group_id"] for p in self.profiles]

    def find(self, name_or_group: Optional[str]) -> Optional[Dict[str, Any]]:
        """A reachable profile by name, group id or profile id (case-insensitive name)."""
        if not name_or_group:
            return None
        needle = name_or_group.strip().lower()
        for p in self.profiles:
            if needle in (p["id"].lower(), p["group_id"].lower(), (p.get("name") or "").lower()):
                return p
        return None

    def name_of(self, group_id: Optional[str]) -> str:
        for p in self.profiles:
            if p["group_id"] == group_id:
                return p.get("name") or group_id
        return group_id or ""


_ctx_cache: Dict[str, Any] = {}
_CTX_TTL = 30.0


def invalidate_profile_cache() -> None:
    _ctx_cache.clear()


async def resolve_key(key: Optional[str]) -> Optional[ProfileContext]:
    if not key:
        return None
    cached = _ctx_cache.get(key)
    if cached and time.time() - cached[0] < _CTX_TTL:
        return cached[1]
    profile = await store.get_by_key(key)
    ctx = None
    if profile:
        children = [] if profile.get("parent_id") else await store.children(profile["id"])
        ctx = ProfileContext(profile=profile, children=children)
    _ctx_cache[key] = (time.time(), ctx)
    return ctx


def key_from_request(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key")


async def require_profile(request: Request) -> ProfileContext:
    ctx = await resolve_key(key_from_request(request))
    if not ctx:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing profile key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return ctx


# --------------------------------------------------------------- legacy ---

@dataclass
class LegacyAccess:
    """Legacy /memory/* caller: the global key (any group) or a profile key (its groups)."""

    ctx: Optional[ProfileContext] = None

    def check_group(self, group_id: str) -> None:
        if self.ctx is not None and group_id not in self.ctx.groups:
            raise HTTPException(status_code=403, detail="This key has no access to that memory")


async def get_api_key(request: Request, api_key: Optional[str] = Security(api_key_header)) -> LegacyAccess:
    key = api_key or key_from_request(request)
    if settings.ADAPTER_API_KEY and key and hmac.compare_digest(key, settings.ADAPTER_API_KEY):
        return LegacyAccess()
    ctx = await resolve_key(key)
    if ctx:
        return LegacyAccess(ctx=ctx)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Could not validate credentials")
