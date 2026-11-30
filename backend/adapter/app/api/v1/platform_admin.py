"""
Admin API of the platform: first-run setup, password login, settings and
memory profiles. Mounted under /admin next to the graph/episode admin API.
"""
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core import auth
from app.core.auth import verify_jwt
from app.core.config import settings
from app.core.presets import PRESETS
from app.services import settings_service
from app.services.graphiti_client import graphiti_client
from app.services.platform import store
from app.services.platform_store import ProfileError, hash_password, verify_password

logger = logging.getLogger(__name__)
router = APIRouter()


# ------------------------------------------------------------------ auth

class SetupRequest(BaseModel):
    token: str
    password: str = Field(..., min_length=8, max_length=200)


class LoginRequest(BaseModel):
    password: str


class PasswordChange(BaseModel):
    current: str
    new: str = Field(..., min_length=8, max_length=200)


@router.get("/setup/status")
async def setup_status():
    """Whether the instance still needs its admin password (no auth)."""
    return {"needs_setup": auth.needs_setup(), "configured": graphiti_client.models_configured()}


@router.post("/setup")
async def setup(req: SetupRequest, request: Request):
    if not auth.needs_setup():
        raise HTTPException(status_code=409, detail="Пароль уже задан")
    ip = request.client.host if request.client else "?"
    auth.check_login_rate(ip)
    if not auth.setup_token_valid(req.token.strip()):
        auth.record_login_failure(ip)
        raise HTTPException(status_code=401, detail="Неверный или просроченный токен установки (новый — в логах контейнера)")
    await store.update_config(password_hash=hash_password(req.password))
    auth.mark_password_set()
    logger.info("Admin password set")
    return {"access_token": auth.create_access_token(), "token_type": "bearer"}


@router.post("/login")
async def login(req: LoginRequest, request: Request):
    if auth.needs_setup():
        raise HTTPException(status_code=409, detail="Сначала задайте пароль")
    ip = request.client.host if request.client else "?"
    auth.check_login_rate(ip)
    cfg = await store.get_config()
    if not verify_password(req.password, cfg.get("password_hash")):
        auth.record_login_failure(ip)
        raise HTTPException(status_code=401, detail="Неверный пароль")
    return {"access_token": auth.create_access_token(), "token_type": "bearer"}


@router.post("/password")
async def change_password(req: PasswordChange, _: str = Depends(verify_jwt)):
    cfg = await store.get_config()
    if not verify_password(req.current, cfg.get("password_hash")):
        raise HTTPException(status_code=401, detail="Текущий пароль неверен")
    await store.update_config(password_hash=hash_password(req.new))
    return {"ok": True}


# -------------------------------------------------------------- settings

class SlotTest(BaseModel):
    slot: str
    base_url: str = ""
    api_key: Optional[str] = None  # None / "__keep__" = the stored key
    model: str = ""


class SettingsSave(BaseModel):
    values: Dict[str, Any]
    reembed: bool = False


@router.get("/settings")
async def get_settings(_: str = Depends(verify_jwt)):
    return settings_service.view()


@router.post("/settings/test")
async def test_settings_slot(req: SlotTest, _: str = Depends(verify_jwt)):
    from app.core.settings_schema import MODEL_SLOTS

    if req.slot not in MODEL_SLOTS:
        raise HTTPException(status_code=400, detail="Unknown slot")
    api_key = req.api_key
    if api_key in (None, settings_service.KEEP):
        api_key = getattr(settings, MODEL_SLOTS[req.slot]["api_key"])
    return await settings_service.test_slot(req.slot, req.base_url, api_key, req.model)


@router.put("/settings")
async def save_settings(req: SettingsSave, _: str = Depends(verify_jwt)):
    try:
        return await settings_service.save(req.values, reembed=req.reembed)
    except settings_service.SettingsError as e:
        raise HTTPException(status_code=400, detail={"message": str(e), **e.details})


@router.post("/settings/restore")
async def restore_settings(_: str = Depends(verify_jwt)):
    try:
        await settings_service.restore_last_good()
    except settings_service.SettingsError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@router.get("/settings/reembed")
async def reembed_status(_: str = Depends(verify_jwt)):
    return settings_service.reembed_job


# -------------------------------------------------------------- profiles

class ProfileCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field("", max_length=4000)
    parent_id: Optional[str] = None
    preset: Optional[str] = None


class ProfileUpdate(BaseModel):
    name: Optional[str] = Field(None, max_length=80)
    description: Optional[str] = Field(None, max_length=4000)
    parent_id: Optional[str] = Field(None, description="'' detaches from the parent")
    preset: Optional[str] = None


async def _profile_stats() -> Dict[str, Dict[str, Any]]:
    res = await graphiti_client._driver.execute_query(
        """
        MATCH (e:Episodic) WHERE e.group_id IS NOT NULL
        RETURN e.group_id AS g, count(e) AS episodes, max(e.created_at) AS last
        """
    )
    pend = await graphiti_client._driver.execute_query(
        "MATCH (p:PendingEpisode) RETURN p.user_id AS g, count(p) AS n"
    )
    stats: Dict[str, Dict[str, Any]] = {}
    for r in res.records:
        last = r["last"].to_native().isoformat() if r["last"] is not None else None
        stats[r["g"]] = {"episodes": r["episodes"], "last_activity": last, "pending": 0}
    for r in pend.records:
        stats.setdefault(r["g"], {"episodes": 0, "last_activity": None})["pending"] = r["n"]
    return stats


@router.get("/presets")
async def presets(_: str = Depends(verify_jwt)):
    return {"presets": PRESETS}


@router.get("/profiles")
async def list_profiles(_: str = Depends(verify_jwt)):
    profiles = await store.list_profiles()
    stats = await _profile_stats()
    for p in profiles:
        p.update(stats.get(p["group_id"], {"episodes": 0, "last_activity": None, "pending": 0}))
    return {"profiles": profiles}


@router.post("/profiles")
async def create_profile(req: ProfileCreate, _: str = Depends(verify_jwt)):
    try:
        profile, key = await store.create_profile(
            req.name, req.description, req.parent_id or None, req.preset
        )
    except ProfileError as e:
        raise HTTPException(status_code=400, detail=str(e))
    auth.invalidate_profile_cache()
    return {"profile": profile, "key": key}


@router.patch("/profiles/{profile_id}")
async def update_profile(profile_id: str, req: ProfileUpdate, _: str = Depends(verify_jwt)):
    fields = req.model_dump(exclude_unset=True)
    try:
        profile = await store.update_profile(profile_id, **fields)
    except ProfileError as e:
        raise HTTPException(status_code=400, detail=str(e))
    auth.invalidate_profile_cache()
    return {"profile": profile}


@router.post("/profiles/{profile_id}/key")
async def issue_key(profile_id: str, _: str = Depends(verify_jwt)):
    """Issue a new key; the previous one stops working immediately."""
    try:
        key = await store.rotate_key(profile_id)
    except ProfileError as e:
        raise HTTPException(status_code=404, detail=str(e))
    auth.invalidate_profile_cache()
    return {"key": key, "profile": await store.get_profile(profile_id)}


@router.delete("/profiles/{profile_id}/key")
async def revoke_key(profile_id: str, _: str = Depends(verify_jwt)):
    await store.revoke_key(profile_id)
    auth.invalidate_profile_cache()
    return {"ok": True}


@router.delete("/profiles/{profile_id}")
async def delete_profile(profile_id: str, delete_data: bool = False, _: str = Depends(verify_jwt)):
    """
    Remove a profile. With delete_data=true its memory is deleted too, after a
    backup of that memory is written to the backup directory.
    """
    profile = await store.get_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    backup_name = None
    if delete_data:
        import os
        from datetime import datetime, timezone
        from app.services.backup_service import BackupService

        os.makedirs(settings.BACKUP_DIR, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_name = f"pre-delete-{profile['group_id']}-{stamp}.tar.gz"
        await BackupService(graphiti_client._driver).write_archive(
            [profile["group_id"]], os.path.join(settings.BACKUP_DIR, backup_name)
        )
        if not await graphiti_client.delete_user(profile["group_id"]):
            raise HTTPException(status_code=500, detail="Не удалось удалить данные памяти")
    await store.delete_profile(profile_id)
    auth.invalidate_profile_cache()
    return {"ok": True, "backup": backup_name}


# --------------------------------------------------------------- routing

class RouteTest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)
    # Unsaved descriptions from the form: {profile_id: description}; a draft child: {"__new__": "..."}
    descriptions: Dict[str, str] = {}
    draft_name: Optional[str] = None


@router.post("/profiles/{profile_id}/route-test")
async def route_test(profile_id: str, req: RouteTest, _: str = Depends(verify_jwt)):
    """Where a record written with this (parent) profile's key would go. Writes nothing."""
    from app.services import router as write_router

    profile = await store.get_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    if profile.get("parent_id"):
        profile = await store.get_profile(profile["parent_id"])
    children = await store.children(profile["id"])
    for c in children:
        if c["id"] in req.descriptions:
            c["description"] = req.descriptions[c["id"]]
    if "__new__" in req.descriptions:
        children.append({"id": "__new__", "group_id": "__new__", "name": req.draft_name or "Новый профиль",
                         "description": req.descriptions["__new__"]})
    if profile["id"] in req.descriptions:
        profile["description"] = req.descriptions[profile["id"]]
    if not children:
        raise HTTPException(status_code=400, detail="У профиля нет дочерних: маршрутизировать некуда")
    return await write_router.route(profile, children, req.text)


@router.get("/profiles/{profile_id}/route-log")
async def route_log(profile_id: str, limit: int = 50, _: str = Depends(verify_jwt)):
    from app.services import memory_service

    profile = await store.get_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    return {"items": await memory_service.route_log(profile["group_id"], max(1, min(limit, 200)))}
