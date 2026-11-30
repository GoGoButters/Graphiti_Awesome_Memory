from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.core import auth
from app.core.auth import LegacyAccess, ProfileContext, require_profile
from app.main import app
from app.services import platform_store as ps
from app.services import settings_service

PARENT = {"id": "p1", "group_id": "main", "name": "Hermes", "description": "", "parent_id": None}
CHILD = {"id": "p2", "group_id": "main-code", "name": "Code", "description": "код и инфраструктура",
         "parent_id": "p1"}


def test_password_hash_roundtrip():
    stored = ps.hash_password("correct horse")
    assert stored.startswith("scrypt$")
    assert ps.verify_password("correct horse", stored)
    assert not ps.verify_password("wrong", stored)
    assert not ps.verify_password("x", None)


def test_keys_and_group_ids():
    key = ps.new_key()
    assert key.startswith("gm_") and len(key) > 40
    assert ps.hash_key(key) != key
    gid = ps.make_group_id("Код и DevOps")
    assert gid.startswith("devops-") or gid.startswith("profile-") or gid.count("-") >= 1
    assert all(c.isalnum() or c in "-_" for c in gid)


def test_profile_context_reach():
    ctx = ProfileContext(profile=PARENT, children=[CHILD])
    assert ctx.groups == ["main", "main-code"]
    assert ctx.find("code") is CHILD and ctx.find("main-code") is CHILD
    assert ctx.find("nope") is None
    assert ctx.name_of("main-code") == "Code"
    child_ctx = ProfileContext(profile=CHILD)
    assert child_ctx.groups == ["main-code"] and child_ctx.find("Hermes") is None


def test_legacy_profile_key_is_scoped():
    LegacyAccess().check_group("anything")
    access = LegacyAccess(ctx=ProfileContext(profile=CHILD))
    access.check_group("main-code")
    with pytest.raises(HTTPException) as e:
        access.check_group("main")
    assert e.value.status_code == 403


@pytest.mark.asyncio
async def test_store_rejects_two_levels(monkeypatch):
    store = ps.PlatformStore(MagicMock())
    monkeypatch.setattr(store, "get_profile", AsyncMock(return_value=CHILD))
    with pytest.raises(ps.ProfileError):
        await store._check_parent(None, "p2")  # parent is itself a child
    monkeypatch.setattr(store, "get_profile", AsyncMock(return_value=PARENT))
    monkeypatch.setattr(store, "children", AsyncMock(return_value=[CHILD]))
    with pytest.raises(ps.ProfileError):
        await store._check_parent("p3", "p1")  # p3 has children, cannot become a child
    with pytest.raises(ps.ProfileError):
        await store._check_parent("p1", "p1")


def test_setup_token_flow(monkeypatch):
    monkeypatch.setitem(auth._state, "password_set", False)
    auth.issue_setup_token()
    token = auth._state["setup_token"]
    assert auth.needs_setup()
    assert not auth.setup_token_valid("wrong")
    assert auth.setup_token_valid(token)
    monkeypatch.setitem(auth._state, "setup_expires", 0)
    assert not auth.setup_token_valid(token)  # expired -> a new one is issued
    assert auth._state["setup_token"] and auth._state["setup_token"] != token


def test_jwt_roundtrip(monkeypatch):
    import asyncio
    from fastapi.security import HTTPAuthorizationCredentials

    monkeypatch.setitem(auth._state, "jwt_secret", "s" * 40)
    token = auth.create_access_token()
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    assert asyncio.run(auth.verify_jwt(creds)) == "admin"
    with pytest.raises(HTTPException):
        asyncio.run(auth.verify_jwt(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token + "x")))


@pytest.mark.asyncio
async def test_v1_requires_key():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.post("/v1/search", json={"query": "x"})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_v1_write_routes_for_parent(monkeypatch):
    from app.services import memory_service as ms

    enqueue = AsyncMock(return_value={"ok": True, "id": "u1", "created_ts": "2026-11-30T00:00:00Z"})
    monkeypatch.setattr(ms, "enqueue", enqueue)
    monkeypatch.setattr(ms, "require_models", lambda: None)
    app.dependency_overrides[require_profile] = lambda: ProfileContext(profile=PARENT, children=[CHILD])
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            auto = await ac.post("/v1/memory", json={"text": "2026-11-30 нода X настроена через Z"})
            explicit = await ac.post("/v1/memory", json={"text": "факт про код", "memory": "Code"})
            denied = await ac.post("/v1/memory", json={"text": "факт", "memory": "Чужая"})
    finally:
        app.dependency_overrides.pop(require_profile, None)
    assert auto.status_code == 200 and auto.json()["memory"] == "Hermes"
    first = enqueue.call_args_list[0].args
    assert first[0] == "main" and first[2]["route"] is True and first[2]["written_by"] == "p1"
    second = enqueue.call_args_list[1].args
    assert second[0] == "main-code" and "route" not in second[2]
    assert denied.status_code == 400


@pytest.mark.asyncio
async def test_mcp_rejects_missing_key():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401


def test_mcp_memories_note():
    from app.mcp_server import _memories_note

    note = _memories_note(ProfileContext(profile=PARENT, children=[CHILD]))
    assert "«Code»: код и инфраструктура" in note
    assert "«Hermes»" in _memories_note(ProfileContext(profile=PARENT))


@pytest.mark.asyncio
async def test_settings_save_refuses_failed_check(monkeypatch):
    monkeypatch.setattr(settings_service, "test_slot", AsyncMock(return_value={"ok": False, "error": "401"}))
    store = MagicMock(save_settings=AsyncMock())
    monkeypatch.setattr(settings_service, "store", store)
    with pytest.raises(settings_service.SettingsError) as e:
        await settings_service.save({"LLM_MODEL": "other-model-xyz", "LLM_BASE_URL": "http://x/v1"})
    assert e.value.details["checks"]["llm"]["ok"] is False
    store.save_settings.assert_not_awaited()


@pytest.mark.asyncio
async def test_settings_keep_secret_and_coerce(monkeypatch):
    monkeypatch.setattr(settings_service, "test_slot", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(settings_service, "apply", lambda values: None)
    store = MagicMock(save_settings=AsyncMock())
    monkeypatch.setattr(settings_service, "store", store)
    before = settings_service.current_values()["LLM_API_KEY"]
    await settings_service.save({"LLM_API_KEY": settings_service.KEEP, "EPISODE_CONCURRENCY": "7"})
    saved = store.save_settings.call_args.args[0]
    assert saved["LLM_API_KEY"] == before
    assert saved["EPISODE_CONCURRENCY"] == 7
