"""Tests for incremental communities: clustering plan, budget, fast-model calls, API."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from graphiti_core.utils.maintenance.community_operations import Neighbor
from httpx import ASGITransport, AsyncClient

from app.core.auth import verify_jwt
from app.core.config import settings
from app.main import app
from app.services import communities as communities_module
from app.services.communities import CommunityService, LLMBudget, plan_clusters


def _link(projection, a, b, weight=1):
    projection.setdefault(a, []).append(Neighbor(node_uuid=b, edge_count=weight))
    projection.setdefault(b, []).append(Neighbor(node_uuid=a, edge_count=weight))


def test_plan_clusters_merges_small_clusters_into_neighbours():
    projection = {}
    for a, b in [("a", "b"), ("b", "c"), ("c", "a"), ("a", "d")]:
        _link(projection, a, b, 3)
    _link(projection, "x", "y", 3)  # pair with no large neighbour
    projection["z"] = []  # isolated
    clusters, unassigned = plan_clusters(projection, min_size=3)
    assert sorted(sorted(c) for c in clusters) == [["a", "b", "c", "d"]]
    assert sorted(unassigned) == ["x", "y", "z"]


def test_plan_clusters_small_member_joins_most_linked_cluster(monkeypatch):
    projection = {}
    _link(projection, "t", "a1", 1)
    _link(projection, "t", "b1", 1)
    _link(projection, "t", "b2", 1)
    fixed = [["a1", "a2", "a3"], ["b1", "b2", "b3"], ["t"]]
    monkeypatch.setattr(
        communities_module._community_ops, "label_propagation", lambda p: [list(c) for c in fixed]
    )
    clusters, unassigned = plan_clusters(projection, min_size=3)
    assert unassigned == []
    assert sorted(clusters[1]) == ["b1", "b2", "b3", "t"]


def test_budget_first_unit_always_fits():
    budget = LLMBudget(10)
    assert budget.allows(50)  # nothing spent yet
    budget.used = 8
    assert budget.allows(2) and not budget.allows(3)
    budget.used = 10
    assert budget.exhausted
    assert LLMBudget(0).allows(10**6) and not LLMBudget(0).exhausted


class FakeLLM:
    def __init__(self):
        self.calls = []

    async def generate_response(self, messages, response_model=None, **kwargs):
        self.calls.append(kwargs.get("prompt_name"))
        if response_model.__name__ == "SummaryDescription":
            return {"description": "Topic name"}
        return {"summary": f"merged{len(self.calls)}"}


def _service(llm=None):
    embedder = MagicMock()
    embedder.create = AsyncMock(return_value=[0.1, 0.2])
    return CommunityService(MagicMock(), llm or FakeLLM(), embedder)


@pytest.mark.asyncio
async def test_summary_costs_n_calls_and_counts_budget():
    llm = FakeLLM()
    service = _service(llm)
    service._budget = LLMBudget(None)
    summary, name, embedding = await service._describe([f"e{i}: s" for i in range(7)])
    assert len(llm.calls) >= 2  # summary + name (one call each now)
    assert service._budget.used >= 2
    assert name == "Topic name" and embedding == [0.1, 0.2]
    assert summary.startswith("merged")


@pytest.mark.asyncio
async def test_pair_failure_falls_back_to_concatenation():
    llm = FakeLLM()
    llm.generate_response = AsyncMock(side_effect=ValueError("bad json"))
    service = _service(llm)
    assert await service._pair("left.", "right.") == "left. right."


def test_full_build_due():
    service = _service()
    now = datetime.now(timezone.utc)
    week = timedelta(days=settings.COMMUNITY_FULL_REBUILD_DAYS)
    assert service.full_build_due({}, now)
    assert service.full_build_due({"build_id": "b", "full_built_at": now}, now)
    fresh = {"full_built_at": now - timedelta(days=1), "last_episode": now}
    assert not service.full_build_due(fresh, now)
    stale = {"full_built_at": now - week, "last_episode": now}
    assert service.full_build_due(stale, now)
    quiet = {"full_built_at": now - week, "last_episode": now - week - timedelta(days=1)}
    assert not service.full_build_due(quiet, now)


@pytest.mark.asyncio
async def test_refresh_small_growth_one_call_per_batch(monkeypatch):
    llm = FakeLLM()
    service = _service(llm)
    service._budget = LLMBudget(None)
    service._texts_for = AsyncMock(return_value=[f"m{i}: s" for i in range(12)])
    service._q = AsyncMock(return_value=[])
    monkeypatch.setattr(settings, "COMMUNITY_UPDATE_BATCH", 10)
    community = {
        "uuid": "c1",
        "summary": "old",
        "members": 50,
        "base": 45,
        "changed_uuids": [f"m{i}" for i in range(12)],
    }
    assert await service._refresh("g", community) == "update"
    assert len(llm.calls) == 2  # ceil(12 / 10), name untouched
    assert "SET c.summary = $summary" in service._q.call_args.args[0]


@pytest.mark.asyncio
async def test_refresh_large_growth_rebuilds_summary():
    llm = FakeLLM()
    service = _service(llm)
    service._budget = LLMBudget(None)
    service._texts_for = AsyncMock(return_value=[f"m{i}: s" for i in range(4)])
    service._q = AsyncMock(return_value=[{"u": ["m0", "m1", "m2", "m3"]}])
    community = {"uuid": "c1", "summary": "old", "members": 4, "base": 2, "changed_uuids": ["m2", "m3"]}
    assert await service._refresh("g", community) == "resummary"
    assert len(llm.calls) == 2  # one summary call + one name call


@pytest.mark.asyncio
async def test_refresh_deferred_when_budget_spent():
    service = _service()
    service._budget = LLMBudget(5)
    service._budget.used = 5
    community = {"uuid": "c1", "summary": "old", "members": 10, "base": 10, "changed_uuids": ["a"]}
    assert await service._refresh("g", community) is None


@pytest.mark.asyncio
async def test_full_build_does_not_swap_when_embedding_fails():
    service = _service()
    service._budget = LLMBudget(None)
    service.embedder.create = AsyncMock(side_effect=RuntimeError("embedder down"))
    service._texts_for = AsyncMock(return_value=["a: s", "b: s", "c: s"])
    service._q = AsyncMock(return_value=[{"uuid": "d1", "members": ["a", "b", "c"]}])
    service._swap = AsyncMock()
    result = await service._continue_full_build("g", "b1")
    assert result == {"drafts_done": 0, "drafts_remaining": 1, "swapped": False}
    service._swap.assert_not_awaited()


def test_community_llm_uses_fast_model_only():
    from app.services.graphiti_client import graphiti_client

    llm = graphiti_client.communities.llm
    assert llm.model == settings.LLM_FAST_MODEL
    assert llm.small_model == settings.LLM_FAST_MODEL


@pytest.mark.asyncio
async def test_backfill_endpoint(mock_graphiti, override_dependencies):
    app.dependency_overrides[verify_jwt] = lambda: "admin"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.post("/admin/communities/backfill", params={"budget": 0})
    assert response.json() == {"status": "started", "budget": None}
    mock_graphiti.run_community_maintenance.assert_awaited_once_with(0)


@pytest.mark.asyncio
async def test_query_returns_communities(mock_graphiti, override_dependencies):
    async def fake_search(*args, communities_out=None, **kwargs):
        if communities_out is None:
            return []
        communities_out.append({"uuid": "c", "name": "Infra", "summary": "s", "score": None})
        return []

    mock_graphiti.search = AsyncMock(side_effect=fake_search)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.post("/memory/query", json={"user_id": "u", "query": "q"})
        plain = await ac.post(
            "/memory/query", json={"user_id": "u", "query": "q", "include_communities": False}
        )
    assert response.json()["communities"][0]["name"] == "Infra"
    assert "communities_out" not in mock_graphiti.search.call_args.kwargs  # last call: opted out
    assert plain.json()["communities"] == []
