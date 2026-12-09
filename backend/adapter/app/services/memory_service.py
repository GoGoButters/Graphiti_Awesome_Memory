"""
Memory operations shared by the REST API (/v1) and the MCP endpoint.

The caller is a ProfileContext (resolved from a profile key): it reaches its
own memory and, for a parent profile, its children. Writes record who wrote
them (written_by); a parent's writes without an explicit target are marked
for routing into the matching child memory.
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.core.auth import ProfileContext
from app.core.config import settings
from app.services.graphiti_client import graphiti_client
from app.services.platform import store

logger = logging.getLogger(__name__)

_TRIVIAL_MESSAGES = {
    "ok", "okay", "ок", "окей", "да", "нет", "ага", "угу", "спасибо", "спс",
    "благодарю", "thanks", "thank you", "thx", "ty", "yes", "no", "+", "👍",
}

_background: set = set()

# Secrets are never stored (see the AGENTS policy), so a lookup for one must not
# return unrelated facts as if they were the answer.
_SECRET_QUERY = re.compile(
    r"(?i)(парол\w*|password|passwd|секрет\w*|credential\w*|private[ _-]?key|"
    r"api[ _-]?key|ssh[ _-]?key|приватн\w+ ключ|root.{0,20}(парол|password))"
)


class MemoryError_(ValueError):
    pass


def is_trivial_message(text: str) -> bool:
    normalized = re.sub(r"[\s.!?,)]+$", "", (text or "").strip().lower())
    return len(normalized) < 4 or normalized in _TRIVIAL_MESSAGES


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


def require_models() -> None:
    if not graphiti_client.models_configured():
        raise MemoryError_("Модели не настроены: задайте их в веб-интерфейсе (Настройки)")


# ------------------------------------------------------------------ write

async def process_episode(group_id: str, text: str, metadata: Dict[str, Any], pending_uuid: Optional[str]) -> None:
    """Background processing of one queued episode (also used by the retry loop)."""
    try:
        if metadata.get("route"):
            if await _route_episode(group_id, text, metadata, pending_uuid):
                return
            metadata = {k: v for k, v in metadata.items() if k != "route"}
        episode_name = await graphiti_client.add_episode(group_id, text, metadata, pending_uuid=pending_uuid)
        if episode_name:
            from app.services import family

            _spawn(_family_check(family, group_id, episode_name))
    except Exception as e:
        logger.error(f"Episode {pending_uuid} for {group_id} failed: {e}")


async def _family_check(family, group_id: str, episode_name: str) -> None:
    try:
        await family.check_episode(group_id, episode_name)
    except Exception as e:
        logger.warning(f"Family check of {episode_name} failed: {e}")


async def _route_episode(group_id: str, text: str, metadata: Dict[str, Any], pending_uuid: Optional[str]) -> bool:
    """
    Split/route a parent's record into its family. Returns True when the record
    was re-queued as routed parts (the original pending episode is then removed),
    False when it should be processed in place unchanged.
    """
    from app.services import router

    parent = await store.get_by_group(group_id)
    children = await store.children(parent["id"]) if parent and not parent.get("parent_id") else []
    if not children:
        return False
    decision = await router.route(parent, children, text)
    await log_route(group_id, text, decision, metadata.get("written_by"))
    parts = decision["parts"]
    if len(parts) == 1 and parts[0]["group_id"] == group_id and parts[0]["text"] == text:
        return False
    base = {k: v for k, v in metadata.items() if k != "route"}
    queued = []
    for part in parts:
        meta = dict(base, router_class=part["memory"])
        if part["group_id"] != group_id:
            meta["routed_from"] = group_id
        uuid = await graphiti_client.save_pending_episode(part["group_id"], part["text"], meta)
        if not uuid:
            raise RuntimeError("could not queue a routed part")
        queued.append((part["group_id"], part["text"], meta, uuid))
    # The parts are durable now; the original record is no longer needed
    if pending_uuid:
        await graphiti_client.delete_pending_episode(group_id, text, pending_uuid)
    for g, t, m, u in queued:
        _spawn(process_episode(g, t, m, u))
    return True


async def log_route(group_id: str, text: str, decision: Dict[str, Any], written_by: Optional[str]) -> None:
    import json

    try:
        await graphiti_client._driver.execute_query(
            """
            CREATE (l:RouteLog {group_id: $g, at: datetime(), written_by: $by, text: $text,
                                parts_json: $parts, fallback: $fallback, ms: $ms})
            """,
            g=group_id, by=written_by, text=text[:2000],
            parts=json.dumps([{"memory": p["memory"], "group_id": p["group_id"], "text": p["text"][:500]}
                              for p in decision["parts"]], ensure_ascii=False),
            fallback=decision.get("fallback"), ms=decision.get("ms", 0),
        )
    except Exception as e:
        logger.warning(f"Route log failed: {e}")


async def route_log(group_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    import json

    res = await graphiti_client._driver.execute_query(
        """
        MATCH (l:RouteLog {group_id: $g})
        RETURN l.at AS at, l.text AS text, l.parts_json AS parts, l.fallback AS fallback, l.ms AS ms
        ORDER BY l.at DESC LIMIT $limit
        """,
        g=group_id, limit=limit,
    )
    return [
        {"at": r["at"].to_native().isoformat() if r["at"] is not None else None, "text": r["text"],
         "parts": json.loads(r["parts"] or "[]"), "fallback": r["fallback"], "ms": r["ms"]}
        for r in res.records
    ]


async def enqueue(group_id: str, text: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Queue an episode: durable PendingEpisode first, extraction in the background."""
    now = datetime.now(timezone.utc)
    if settings.SKIP_TRIVIAL_MESSAGES and is_trivial_message(text):
        return {"ok": True, "id": "skipped", "created_ts": now, "group_id": group_id}
    pending_uuid = await graphiti_client.save_pending_episode(group_id, text, metadata)
    _spawn(process_episode(group_id, text, metadata, pending_uuid))
    return {"ok": True, "id": pending_uuid or "queued", "created_ts": now, "group_id": group_id}


async def write(ctx: ProfileContext, text: str, memory: Optional[str] = None) -> Dict[str, Any]:
    require_models()
    text = (text or "").strip()
    if not text:
        raise MemoryError_("Пустой текст")
    if memory:
        target = ctx.find(memory)
        if not target:
            names = ", ".join(p["name"] for p in ctx.profiles)
            raise MemoryError_(f"Память «{memory}» недоступна этому ключу. Доступны: {names}")
    else:
        target = ctx.profile
    metadata = {"source": ctx.profile["name"], "written_by": ctx.id, "agent": ctx.profile["name"]}
    if target is ctx.profile and ctx.children and not memory:
        metadata["route"] = True
    result = await enqueue(target["group_id"], text, metadata)
    result["memory"] = target["name"]
    return result


# Only an explicit move/replacement counts, and only together with a shared
# identifier: "the relay was moved from A to B" over "the relay was set up on A".
_MOVED = re.compile(r"(?i)(перенес\w*|перенос\w*|переехал\w*|замен\w*|вывед\w*|"
                    r"\bmoved\b|\brelocated\b|\breplaced\b|\bdecommissioned\b)")
_IDENT = re.compile(r"(?i)(\d{1,3}(?:\.\d{1,3}){3}|\b\d+(?:\.\d+)+\b|"
                    r"\b[a-zа-я0-9][a-zа-я0-9_.:-]*\d[a-zа-я0-9_.:-]*\b|"
                    r"\b[a-z][a-z0-9_-]{4,}\b)")


def _tokens(text: str) -> set:
    """Identifiers and long names: IPs, versions, host/token names."""
    return {t.lower() for t in _IDENT.findall(text or "")}


def _day(value) -> str:
    return str(value or "")[:10]


def _mark_superseded(results: List[Dict[str, Any]]) -> None:
    """Flag a result a better-ranked result says was moved or replaced.

    Graphiti invalidates a fact only when the write model recognises a
    contradiction; a record ("relay was set up on A", then "relay moved from A to
    B") is never invalidated. A higher-ranked line with an explicit move verb and
    a shared identifier is enough to warn the reader. Both must carry dates and
    the better-ranked one must not be older.
    """
    for i, item in enumerate(results):
        if not _day(item.get("date")) or "probably_outdated" in item:
            continue
        item_tokens = _tokens(item.get("text") or "")
        for other in results[:i]:
            other_day = _day(other.get("date"))
            if not other_day or other_day < _day(item["date"]):
                continue
            if not _MOVED.search(other.get("text") or ""):
                continue
            if item_tokens & _tokens(other.get("text") or ""):
                item["probably_outdated"] = True
                break


def _merge_results(*groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge already-filtered facts/records/topics into one list by score."""
    merged: List[Dict[str, Any]] = []
    for group in groups:
        merged.extend(group)
    return sorted(merged, key=lambda r: -float(r.get("score") or 0.0))


def _merge_results(*groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge already-filtered facts/records/topics into one list by score."""
    merged: List[Dict[str, Any]] = []
    for group in groups:
        merged.extend(group)
    return sorted(merged, key=lambda r: -float(r.get("score") or 0.0))


def _ranked_results(ranked: List[Dict[str, Any]], no_data: bool) -> List[Dict[str, Any]]:
    """One ordered list for rendering: facts, records and topics by score."""
    if no_data:
        return []
    out = []
    for c in ranked:
        payload = c["payload"]
        item = {"kind": c["kind"], "score": round(float(c["score"]), 4)}
        if c["kind"] == "fact":
            item.update(text=payload["fact"], memory=payload.get("memory"),
                        date=payload.get("valid_at") or payload.get("created_at"),
                        stale=bool(payload.get("stale")))
        elif c["kind"] == "episode":
            item.update(text=payload["text"], memory=payload.get("memory"),
                        date=payload.get("created_at"), agent=payload.get("agent") or "")
        else:
            item.update(text=f"{payload.get('name')}: {payload.get('summary') or ''}".strip(": "),
                        memory=payload.get("memory"), date=None)
        out.append(item)
    return out


# ----------------------------------------------------------------- search

async def search(
    ctx: ProfileContext,
    query: str,
    limit: int = 10,
    history: bool = False,
    memory: Optional[str] = None,
) -> Dict[str, Any]:
    require_models()
    if _SECRET_QUERY.search(query or ""):
        # Secrets are never stored (platform policy), so a lookup for one must not
        # return related facts as if they answered the question.
        return {"facts": [], "episodes": [], "topics": [], "no_data": True,
                "no_direct_answer": False, "degraded": False,
                "memories": [p["name"] for p in ctx.profiles]}
    if memory:
        target = ctx.find(memory)
        if not target:
            raise MemoryError_(f"Память «{memory}» недоступна этому ключу")
        groups = [target["group_id"]]
    else:
        groups = ctx.groups
    communities: List[Dict[str, Any]] = []
    from app.services import retrieval

    # Raw episode text runs alongside the graph search: it is cheap (index lookups)
    # and covers the exact values graph extraction does not lift into facts.
    episode_task = None
    if settings.SEARCH_EPISODES_ENABLED and not history and query.strip():
        episode_task = asyncio.create_task(retrieval.episode_candidates(
            graphiti_client._driver, groups, query, limit=settings.SEARCH_EPISODES_LIMIT
        ))
    try:
        hits = await graphiti_client.search(
            groups[0], query, limit, include_invalid=True if history else None,
            communities_out=communities, group_ids=groups,
        )
    except Exception:
        if episode_task is not None:
            episode_task.cancel()
        raise
    family_outdated = set()
    if len(groups) > 1 and hits:
        res = await graphiti_client._driver.execute_query(
            "MATCH ()-[r:RELATES_TO]->() WHERE r.uuid IN $u AND r.family_invalid_at IS NOT NULL RETURN r.uuid AS u",
            u=[h.uuid for h in hits],
        )
        family_outdated = {r["u"] for r in res.records}
        if not history:
            hits = [h for h in hits if h.uuid not in family_outdated]
    from app.services.retrieval import redact

    facts = []
    for h in hits:
        md = h.metadata or {}
        stale = bool(md.get("invalid_at") or md.get("expired_at") or h.uuid in family_outdated)
        facts.append({
            "fact": redact(h.fact),
            "score": round(float(h.score), 3),
            "memory": ctx.name_of(md.get("group_id")),
            "created_at": h.created_at.isoformat() if h.created_at else None,
            "valid_at": md.get("valid_at"),
            "invalid_at": md.get("invalid_at"),
            "stale": stale,
        })
    if history:
        facts = await _attach_sources(facts, hits)
        for f in facts:
            if f.get("source"):
                f["source"] = redact(f["source"])
    if len(groups) > 1:
        from app.services import family

        try:
            facts = await family.expand_search(query, facts, hits, groups, limit, ctx.name_of)
        except Exception as e:
            logger.warning(f"Family search expansion failed: {e}")

    # Second hop: the question may name a stand while the record names the container
    # ("test stand -> openclaw-test -> 192.168.1.164"). Search again with the entity
    # names of the best facts so the record that carries the value is in the pool.
    second_hop_entities: List[str] = []
    if not history and hits:
        try:
            uuids = []
            for h in hits[:3]:
                md = h.metadata or {}
                for key in ("source_node_uuid", "target_node_uuid"):
                    if md.get(key):
                        uuids.append(md[key])
            if uuids:
                res = await graphiti_client._driver.execute_query(
                    "MATCH (n:Entity) WHERE n.uuid IN $u RETURN n.name AS name LIMIT 8", u=uuids
                )
                second_hop_entities = [r["name"] for r in res.records if r["name"]]
        except Exception as e:
            logger.warning(f"Second-hop entity lookup failed: {type(e).__name__}")

    # Raw episode text: exact values (IPs, versions, prices, identifiers) that
    # graph extraction did not lift into a fact are still findable there.
    episodes: List[Dict[str, Any]] = []
    if episode_task is not None:
        try:
            found = await episode_task
        except Exception as e:
            logger.warning(f"Episode search failed: {type(e).__name__}: {e}")
            found = []
        if second_hop_entities:
            try:
                more = await retrieval.episode_candidates(
                    graphiti_client._driver, groups,
                    " ".join(second_hop_entities[:6]),
                    limit=settings.SEARCH_EPISODES_LIMIT,
                )
                seen = {e["uuid"] for e in found}
                found = sorted(found + [m for m in more if m["uuid"] not in seen],
                               key=lambda e: -float(e["score"]))
            except Exception as e:
                logger.warning(f"Second-hop record search failed: {type(e).__name__}")
        for e in found:
            episodes.append({
                "text": e["text"],
                "score": round(float(e["score"]), 4),
                "memory": ctx.name_of(e["group_id"]),
                "created_at": e["created_at"].isoformat() if hasattr(e["created_at"], "isoformat") else e["created_at"],
                "agent": e.get("agent") or "",
                "uuid": e["uuid"],
            })

    if history:
        # History keeps the previous behaviour: no fusion, dedupe, floor or gate,
        # so outdated versions and their sources are all returned.
        topics = [
            {"name": c.get("name"), "summary": c.get("summary"), "memory": ctx.name_of(c.get("group_id"))}
            for c in communities
        ]
        return {"facts": facts[:limit], "episodes": [], "topics": topics,
                "no_data": False, "no_direct_answer": False, "degraded": False,
                "memories": [p["name"] for p in ctx.profiles if p["group_id"] in groups]}

    # One cross-encoder pass over facts, records and topics makes their scores
    # comparable, so the answer is one ranked list and one threshold works for all.
    topic_payloads = [
        {"name": c.get("name"), "summary": c.get("summary"), "memory": ctx.name_of(c.get("group_id"))}
        for c in communities
    ]
    # Rerank cost grows with the batch: send the best candidates only, the cut is
    # generous relative to what the answer shows.
    candidates = [
        {"kind": "fact", "text": f["fact"], "payload": f} for f in facts[: max(limit, 8)]
    ] + [
        {"kind": "episode", "text": e["text"], "payload": e}
        for e in episodes[: settings.SEARCH_EPISODES_LIMIT]
    ] + [
        {"kind": "topic", "text": f"{t['name']}. {t['summary'] or ''}", "payload": t}
        for t in topic_payloads[:6]
        if (t.get("name") or t.get("summary"))
    ]
    # The fusion pass always reranks: one cross-encoder call over facts and
    # episodes is what makes their scores comparable (graphiti's own edge rerank
    # is optional, see USE_RERANKER).
    reranker = None
    embedder = None
    try:
        reranker = graphiti_client.client.cross_encoder
    except Exception:
        reranker = None
    try:
        embedder = graphiti_client.client.embedder
    except Exception:
        embedder = None
    reranked = False
    mode = "rrf"
    if candidates:
        ranked, mode = await retrieval.rank_candidates(reranker, query, candidates, embedder=embedder)
        reranked = mode == "cross_encoder"
        ranked = retrieval.dedupe_ranked(ranked)
    else:
        ranked = []
    facts = [
        dict(c["payload"], score=round(float(c["score"]), 4))
        for c in ranked if c["kind"] == "fact"
    ]
    episodes = [
        dict(c["payload"], score=round(float(c["score"]), 4))
        for c in ranked if c["kind"] == "episode"
    ]
    ranked_topics = [
        dict(c["payload"], score=round(float(c["score"]), 4))
        for c in ranked if c["kind"] == "topic"
    ]

    no_data = False
    no_direct_answer = False
    if not reranked and (facts or episodes):
        # Without the cross-encoder neither RRF nor cosine says "relevant": keep
        # only entries that actually share a term with the question.
        facts = [f for f in facts if retrieval.shares_term(query, f["fact"])]
        episodes = [e for e in episodes if retrieval.shares_term(query, e["text"])]
        if not facts and not episodes:
            no_data = True
    min_score = settings.SEARCH_MIN_SCORE if reranked else 0.0
    if min_score > 0:
        facts = [f for f in facts if f["score"] >= min_score]
        episodes = [e for e in episodes if e["score"] >= min_score]
        ranked_topics = [t for t in ranked_topics if t["score"] >= min_score]
        no_data = not facts and not episodes
    if mode == "embedding" and settings.SEARCH_EMBEDDING_MIN_SCORE > 0:
        floor = settings.SEARCH_EMBEDDING_MIN_SCORE
        facts = [f for f in facts if f["score"] >= floor]
        episodes = [e for e in episodes if e["score"] >= floor]
        ranked_topics = [t for t in ranked_topics if t["score"] >= floor]
        if not facts and not episodes:
            no_data = True
    if reranked:
        # Value-type bonus applies only to what already passed the floor: it may
        # reorder, never lift an irrelevant entry above the threshold.
        for item in facts:
            item["score"] = round(item["score"] + retrieval.value_boost(query, item["fact"]), 4)
        for item in episodes:
            item["score"] = round(item["score"] + retrieval.value_boost(query, item["text"]), 4)
        for item in ranked_topics:
            item["score"] = round(item["score"] + retrieval.value_boost(query, item["text"]), 4)

    facts = facts[:limit]
    episodes = episodes[: settings.SEARCH_EPISODES_MAX_SHOWN]

    # A cross-encoder score alone cannot tell "shares the topic" from "answers the
    # question" (a password question scores 0.4 on Remnawave facts). Below the
    # confident band, ask the fast model before claiming the memory has an answer.
    if settings.SEARCH_ANSWER_GATE and not history and not no_data and (facts or episodes):
        top = max([f["score"] for f in facts[:3]] + [e["score"] for e in episodes[:2]] or [0.0])
        # Without rerank scores nothing separates "related" from "the answer", so
        # the model decides; with scores it only runs below the confident band.
        if not reranked or top < settings.SEARCH_GATE_BELOW_SCORE:
            judged = await retrieval.answer_gate(
                graphiti_client.llm_http, settings.LLM_MODEL,
                query,
                [f["fact"] for f in facts[:3]] + [e["text"] for e in episodes[:2]],
            )
            if judged is False:
                if mode == "rrf":
                    # No ordering signal at all: report no data instead of noise.
                    no_data = True
                    facts, episodes = [], []
                else:
                    # Relevant records exist, but none states the answer: keep them
                    # and let the caller see that this is context, not the answer.
                    no_direct_answer = True

    if facts and episodes and episodes[0]["score"] <= facts[0]["score"]:
        # Keep the response compact: fewer raw records when facts already answer
        episodes = episodes[: max(1, settings.SEARCH_EPISODES_MAX_SHOWN // 2)]

    ranked_topics = ranked_topics[: settings.SEARCH_COMMUNITIES_LIMIT]
    topics = [] if no_data else ranked_topics
    # Build the answer from the lists that already went through the floor, the
    # limit and the per-kind caps, so the rendered answer cannot exceed them.
    if no_data:
        results = []
    else:
        results = _merge_results(
            [{"kind": "fact", "score": f["score"], "text": f["fact"], "memory": f.get("memory"),
              "date": f.get("valid_at") or f.get("created_at"), "stale": bool(f.get("stale"))}
             for f in facts],
            [{"kind": "episode", "score": e["score"], "text": e["text"], "memory": e.get("memory"),
              "date": e.get("created_at"), "agent": e.get("agent") or ""}
             for e in episodes],
            [{"kind": "topic", "score": t.get("score") or 0.0,
              "text": f"{t.get('name')}: {t.get('summary') or ''}".strip(": "),
              "memory": t.get("memory"), "date": None}
             for t in topics],
        )
        _mark_superseded(results)
    return {
        "facts": facts,
        "episodes": episodes,
        "results": results,
        "topics": topics,
        "no_data": no_data,
        "no_direct_answer": no_direct_answer,
        "degraded": bool(candidates) and not reranked,
        "memories": [p["name"] for p in ctx.profiles if p["group_id"] in groups],
    }


async def _attach_sources(facts: List[Dict[str, Any]], hits) -> List[Dict[str, Any]]:
    """For outdated facts: a fragment of the episode they came from."""
    uuids = [
        (h.metadata or {}).get("episode_uuid") for h, f in zip(hits, facts) if f["stale"]
    ]
    uuids = [u for u in uuids if u]
    if not uuids:
        return facts
    res = await graphiti_client._driver.execute_query(
        "MATCH (e:Episodic) WHERE e.uuid IN $u RETURN e.uuid AS u, e.content AS c", u=uuids
    )
    content = {r["u"]: (r["c"] or "").replace("\n", " ")[:300] for r in res.records}
    for h, f in zip(hits, facts):
        u = (h.metadata or {}).get("episode_uuid")
        if f["stale"] and u in content:
            f["source"] = content[u]
    return facts


# --------------------------------------------------------------- activity

_TYPED_HEADER = re.compile(r"^\[\w+\]\s*\S+\s*\|\s*проект:\s*(?P<project>[^|]+)\|\s*тип:\s*(?P<kind>\w+)")


def _headline(content: str) -> str:
    """First meaningful line; typed records ("[code] date | проект: X | тип: Y") get "X (Y): <next line>"."""
    lines = [l.strip() for l in content.strip().splitlines() if l.strip()]
    if not lines:
        return ""
    m = _TYPED_HEADER.match(lines[0])
    if m and len(lines) > 1:
        body = re.sub(r"^\w+:\s*", "", lines[1])
        return f"{m['project'].strip()} ({m['kind']}): {body}"
    return lines[0]


async def activity(ctx: ProfileContext, days: int = 3, limit: int = 30) -> List[Dict[str, Any]]:
    """Recent episodes in the reachable memories written by someone else."""
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 90)))
    res = await graphiti_client._driver.execute_query(
        """
        MATCH (e:Episodic)
        WHERE e.group_id IN $groups AND e.created_at >= $since
          AND coalesce(e.written_by, '') <> $me
        RETURN e.group_id AS g, e.written_by AS by, e.agent AS agent, e.source_description AS src,
               e.routed_from AS routed_from, e.created_at AS t, e.content AS c
        ORDER BY e.created_at DESC LIMIT $limit
        """,
        groups=ctx.groups, since=since, me=ctx.id, limit=max(1, min(limit, 100)),
    )
    names = {p["id"]: p["name"] for p in await store.list_profiles()}
    out = []
    for r in res.records:
        t = r["t"].to_native() if hasattr(r["t"], "to_native") else r["t"]
        first = _headline(r["c"] or "")
        out.append({
            "at": t.isoformat() if t else None,
            "memory": ctx.name_of(r["g"]),
            "by": names.get(r["by"]) or r["agent"] or (r["src"] or "").replace(" (user)", ""),
            "routed": bool(r["routed_from"]),
            "text": first[:200],
        })
    return out


# --------------------------------------------------------------- overview

async def overview(ctx: ProfileContext, topics: int = 5) -> List[Dict[str, Any]]:
    out = []
    for p in ctx.profiles:
        res = await graphiti_client._driver.execute_query(
            "MATCH (e:Episodic {group_id: $g}) RETURN count(e) AS n", g=p["group_id"]
        )
        comms = await graphiti_client.get_communities(p["group_id"], limit=topics)
        out.append({
            "memory": p["name"],
            "role": "own" if p["id"] == ctx.id else "child",
            "description": p.get("description") or "",
            "episodes": res.records[0]["n"] if res.records else 0,
            "topics": [{"name": c["name"], "summary": (c.get("summary") or "")[:300]} for c in comms],
        })
    return out


async def episodes(ctx: ProfileContext, memory: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    target = ctx.find(memory) if memory else ctx.profile
    if not target:
        raise MemoryError_(f"Память «{memory}» недоступна этому ключу")
    eps = await graphiti_client.get_user_episodes(target["group_id"], limit=max(1, min(limit, 200)))
    return [{**e, "memory": target["name"]} for e in eps]
