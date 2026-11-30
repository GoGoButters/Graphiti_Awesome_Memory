"""
Platform data in Neo4j: memory profiles with their keys, and the instance
configuration (UI-managed settings, admin password hash, JWT secret).

(:Profile {id, group_id, name, description, parent_id, preset,
           key_hash, key_prefix, key_created_at, created_at, updated_at})
(:PlatformConfig {id: 'instance', settings_json, last_good_json,
                  password_hash, jwt_secret, embedding_json})

A profile owns one Graphiti group (group_id). Hierarchy is one level deep:
a top-level profile may have children; a child has no children of its own.
Each profile has at most one key; the key is stored as a sha256 hash and
shown once, when it is issued.
"""
import hashlib
import hmac
import json
import re
import secrets
import uuid as uuid_lib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

KEY_PREFIX = "gm_"
_GROUP_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_PROFILE_FIELDS = (
    "id", "group_id", "name", "description", "parent_id", "preset",
    "key_prefix", "key_created_at", "created_at", "updated_at",
)


class ProfileError(ValueError):
    pass


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: Optional[str]) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, salt_hex, digest_hex = stored.split("$", 2)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(digest.hex(), digest_hex)


def make_group_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:24] or "profile"
    return f"{slug}-{secrets.token_hex(3)}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(record: Dict[str, Any]) -> Dict[str, Any]:
    return {k: record.get(k) for k in _PROFILE_FIELDS}


class PlatformStore:
    def __init__(self, driver):
        self.driver = driver

    async def _q(self, query: str, **params) -> List[Dict[str, Any]]:
        result = await self.driver.execute_query(query, **params)
        return [dict(r) for r in result.records]

    async def ensure_schema(self) -> None:
        for q in (
            "CREATE INDEX profile_id IF NOT EXISTS FOR (p:Profile) ON (p.id)",
            "CREATE INDEX profile_key IF NOT EXISTS FOR (p:Profile) ON (p.key_hash)",
            "CREATE INDEX profile_group IF NOT EXISTS FOR (p:Profile) ON (p.group_id)",
        ):
            await self._q(q)

    # ---------------------------------------------------------------- config

    async def get_config(self) -> Dict[str, Any]:
        rows = await self._q("MATCH (c:PlatformConfig {id: 'instance'}) RETURN properties(c) AS c")
        return rows[0]["c"] if rows else {}

    async def update_config(self, **fields) -> None:
        await self._q(
            "MERGE (c:PlatformConfig {id: 'instance'}) SET c += $fields",
            fields={k: v for k, v in fields.items()},
        )

    async def get_settings(self) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        cfg = await self.get_config()
        current = json.loads(cfg["settings_json"]) if cfg.get("settings_json") else None
        last_good = json.loads(cfg["last_good_json"]) if cfg.get("last_good_json") else None
        return current, last_good

    async def save_settings(self, values: Dict[str, Any], good: bool) -> None:
        fields = {"settings_json": json.dumps(values, ensure_ascii=False), "settings_updated_at": _now()}
        if good:
            fields["last_good_json"] = fields["settings_json"]
        await self.update_config(**fields)

    # -------------------------------------------------------------- profiles

    async def list_profiles(self) -> List[Dict[str, Any]]:
        rows = await self._q("MATCH (p:Profile) RETURN properties(p) AS p ORDER BY p.created_at")
        return [_clean(r["p"]) | {"has_key": bool(r["p"].get("key_hash"))} for r in rows]

    async def get_profile(self, profile_id: str) -> Optional[Dict[str, Any]]:
        rows = await self._q("MATCH (p:Profile {id: $id}) RETURN properties(p) AS p", id=profile_id)
        return _clean(rows[0]["p"]) | {"has_key": bool(rows[0]["p"].get("key_hash"))} if rows else None

    async def get_by_group(self, group_id: str) -> Optional[Dict[str, Any]]:
        rows = await self._q("MATCH (p:Profile {group_id: $g}) RETURN properties(p) AS p", g=group_id)
        return _clean(rows[0]["p"]) if rows else None

    async def get_by_key(self, key: str) -> Optional[Dict[str, Any]]:
        if not key or not key.startswith(KEY_PREFIX):
            return None
        rows = await self._q("MATCH (p:Profile {key_hash: $h}) RETURN properties(p) AS p", h=hash_key(key))
        return _clean(rows[0]["p"]) if rows else None

    async def children(self, profile_id: str) -> List[Dict[str, Any]]:
        rows = await self._q(
            "MATCH (p:Profile {parent_id: $id}) RETURN properties(p) AS p ORDER BY p.created_at", id=profile_id
        )
        return [_clean(r["p"]) for r in rows]

    async def _check_parent(self, profile_id: Optional[str], parent_id: Optional[str]) -> None:
        if not parent_id:
            return
        if parent_id == profile_id:
            raise ProfileError("Профиль не может быть дочерним самому себе")
        parent = await self.get_profile(parent_id)
        if not parent:
            raise ProfileError("Родительский профиль не найден")
        if parent.get("parent_id"):
            raise ProfileError("Родитель сам является дочерним профилем: допустим один уровень")
        if profile_id and await self.children(profile_id):
            raise ProfileError("У профиля есть дочерние: он не может стать дочерним")

    async def create_profile(
        self,
        name: str,
        description: str = "",
        parent_id: Optional[str] = None,
        preset: Optional[str] = None,
        group_id: Optional[str] = None,
        issue_key: bool = True,
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        name = (name or "").strip()
        if not name:
            raise ProfileError("Нужно имя профиля")
        await self._check_parent(None, parent_id)
        group_id = group_id or make_group_id(name)
        if not _GROUP_RE.match(group_id):
            raise ProfileError("group_id: только латиница, цифры, '-' и '_'")
        if await self.get_by_group(group_id):
            raise ProfileError(f"Группа {group_id} уже принадлежит профилю")
        key = new_key() if issue_key else None
        now = _now()
        props = {
            "id": str(uuid_lib.uuid4()), "group_id": group_id, "name": name,
            "description": (description or "").strip(), "parent_id": parent_id, "preset": preset,
            "key_hash": hash_key(key) if key else None, "key_prefix": key[:10] if key else None,
            "key_created_at": now if key else None, "created_at": now, "updated_at": now,
        }
        await self._q("CREATE (p:Profile) SET p = $props", props={k: v for k, v in props.items() if v is not None})
        return _clean(props) | {"has_key": bool(key)}, key

    async def update_profile(self, profile_id: str, **fields) -> Dict[str, Any]:
        current = await self.get_profile(profile_id)
        if not current:
            raise ProfileError("Профиль не найден")
        allowed = {k: v for k, v in fields.items() if k in ("name", "description", "parent_id", "preset")}
        if "name" in allowed and not (allowed["name"] or "").strip():
            raise ProfileError("Нужно имя профиля")
        if "parent_id" in allowed:
            allowed["parent_id"] = allowed["parent_id"] or None
            await self._check_parent(profile_id, allowed["parent_id"])
        allowed["updated_at"] = _now()
        await self._q(
            """
            MATCH (p:Profile {id: $id})
            SET p += $set
            FOREACH (k IN $unset | REMOVE p.parent_id)
            """,
            id=profile_id,
            set={k: v for k, v in allowed.items() if v is not None},
            unset=["parent_id"] if "parent_id" in allowed and allowed["parent_id"] is None else [],
        )
        return await self.get_profile(profile_id)

    async def rotate_key(self, profile_id: str) -> str:
        if not await self.get_profile(profile_id):
            raise ProfileError("Профиль не найден")
        key = new_key()
        await self._q(
            "MATCH (p:Profile {id: $id}) SET p.key_hash = $h, p.key_prefix = $prefix, p.key_created_at = $now",
            id=profile_id, h=hash_key(key), prefix=key[:10], now=_now(),
        )
        return key

    async def revoke_key(self, profile_id: str) -> None:
        await self._q(
            "MATCH (p:Profile {id: $id}) REMOVE p.key_hash, p.key_prefix, p.key_created_at", id=profile_id
        )

    async def delete_profile(self, profile_id: str) -> Optional[Dict[str, Any]]:
        """Removes the profile node; its children become top-level. Data is not touched here."""
        profile = await self.get_profile(profile_id)
        if not profile:
            return None
        await self._q("MATCH (c:Profile {parent_id: $id}) REMOVE c.parent_id", id=profile_id)
        await self._q("MATCH (p:Profile {id: $id}) DETACH DELETE p", id=profile_id)
        return profile

    async def sync_groups(self, groups: List[str]) -> List[str]:
        """Profiles (without keys) for existing groups that have none yet."""
        created = []
        for g in groups:
            if not await self.get_by_group(g):
                await self.create_profile(name=g, group_id=g, issue_key=False)
                created.append(g)
        return created
