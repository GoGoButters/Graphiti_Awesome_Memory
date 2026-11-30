from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import memory_service as ms
from app.services import router

MAIN = {"id": "p1", "group_id": "main", "name": "Hermes", "description": ""}
CODE = {"id": "p2", "group_id": "code", "name": "Code", "description": "код и серверы", "parent_id": "p1"}


def test_parse_variants():
    assert router._parse('```json\n{"parts": [{"store": 1, "text": "a"}]}\n```') == [{"store": 1, "text": "a"}]
    assert router._parse("not json") is None
    assert router._parse('{"parts": []}') is None
    assert router._parse('{"parts": [{"store": "x", "text": "a"}]}') is None


def test_stores_block_lists_descriptions():
    block = router._stores_block(MAIN, [CODE])
    assert "0. «Hermes» (main)" in block and "1. «Code»: код и серверы" in block


@pytest.mark.asyncio
async def test_single_part_keeps_original_text(monkeypatch):
    monkeypatch.setattr(router, "_ask", AsyncMock(return_value='{"parts": [{"store": 1, "text": "paraphrase"}]}'))
    r = await router.route(MAIN, [CODE], "2026-11-30 nginx на .107 перенастроен")
    assert r["fallback"] is None
    assert r["parts"] == [{"group_id": "code", "memory": "Code", "text": "2026-11-30 nginx на .107 перенастроен"}]


@pytest.mark.asyncio
async def test_split_and_fallbacks(monkeypatch):
    text = "Купил билеты в Казань на 5 декабря. Docker на .107 обновлён до 27."
    monkeypatch.setattr(router, "_ask", AsyncMock(return_value=(
        '{"parts": [{"store": 0, "text": "Купил билеты в Казань на 5 декабря."},'
        ' {"store": 1, "text": "Docker на .107 обновлён до 27."}]}')))
    r = await router.route(MAIN, [CODE], text)
    assert [p["group_id"] for p in r["parts"]] == ["main", "code"]

    monkeypatch.setattr(router, "_ask", AsyncMock(return_value='{"parts": [{"store": 0, "text": "a"}, {"store": 1, "text": "b"}]}'))
    r = await router.route(MAIN, [CODE], text)
    assert r["fallback"] == "split dropped too much text" and r["parts"][0]["text"] == text

    monkeypatch.setattr(router, "_ask", AsyncMock(return_value='{"parts": [{"store": 5, "text": "x"}]}'))
    assert (await router.route(MAIN, [CODE], text))["fallback"] == "unparsable answer"

    monkeypatch.setattr(router, "_ask", AsyncMock(side_effect=RuntimeError("down")))
    r = await router.route(MAIN, [CODE], text)
    assert r["fallback"].startswith("error") and r["parts"][0]["group_id"] == "main"


@pytest.mark.asyncio
async def test_routed_parts_are_requeued_before_original_is_dropped(monkeypatch):
    client = MagicMock()
    client.save_pending_episode = AsyncMock(side_effect=["n1", "n2"])
    client.delete_pending_episode = AsyncMock()
    client.add_episode = AsyncMock(return_value=None)
    monkeypatch.setattr(ms, "graphiti_client", client)
    fake_store = MagicMock(get_by_group=AsyncMock(return_value=MAIN), children=AsyncMock(return_value=[CODE]))
    monkeypatch.setattr(ms, "store", fake_store)
    monkeypatch.setattr(ms, "log_route", AsyncMock())
    monkeypatch.setattr(router, "route", AsyncMock(return_value={"parts": [
        {"group_id": "main", "memory": "Hermes", "text": "личное"},
        {"group_id": "code", "memory": "Code", "text": "техническое"},
    ], "fallback": None, "ms": 5}))

    await ms.process_episode("main", "личное. техническое", {"route": True, "written_by": "p1"}, "orig")
    import asyncio
    await asyncio.gather(*ms._background)

    saved = client.save_pending_episode.call_args_list
    assert [c.args[0] for c in saved] == ["main", "code"]
    assert "route" not in saved[1].args[2] and saved[1].args[2]["routed_from"] == "main"
    assert "routed_from" not in saved[0].args[2]
    client.delete_pending_episode.assert_awaited_once_with("main", "личное. техническое", "orig")
    assert {c.args[0] for c in client.add_episode.call_args_list} == {"main", "code"}


@pytest.mark.asyncio
async def test_unrouted_record_is_processed_in_place(monkeypatch):
    client = MagicMock(add_episode=AsyncMock(return_value=None), save_pending_episode=AsyncMock())
    monkeypatch.setattr(ms, "graphiti_client", client)
    monkeypatch.setattr(ms, "store", MagicMock(get_by_group=AsyncMock(return_value=MAIN),
                                               children=AsyncMock(return_value=[CODE])))
    monkeypatch.setattr(ms, "log_route", AsyncMock())
    monkeypatch.setattr(router, "route", AsyncMock(return_value={"parts": [
        {"group_id": "main", "memory": "Hermes", "text": "личное"}], "fallback": None, "ms": 1}))
    await ms.process_episode("main", "личное", {"route": True}, "orig")
    client.save_pending_episode.assert_not_awaited()
    args = client.add_episode.call_args
    assert args.args[0] == "main" and "route" not in args.args[2] and args.kwargs["pending_uuid"] == "orig"


def test_same_thing_guard():
    from app.services.family import same_thing

    assert same_thing("Netherlands", "Нидерланды", 0.989)
    assert same_thing("n8n", "n8n_app", 0.962)
    assert not same_thing("Xray 26.7.28", "xray 26.3.27", 0.99)
    assert not same_thing("deepseek-v4-pro", "deepseek-v4-flash", 0.962)
    assert not same_thing("Москва", "MOSCOW", 0.963)


def test_activity_headline():
    from app.services.memory_service import _headline

    typed = "[code] 2026-11-30 | проект: graphiti-memory | тип: result\nСделано: бэкап переписан\nПроверено: тесты"
    assert _headline(typed) == "graphiti-memory (result): бэкап переписан"
    assert _headline("2026-11-29: Hermes переведён на opencode-go\nещё") == "2026-11-29: Hermes переведён на opencode-go"
    assert _headline("") == ""
