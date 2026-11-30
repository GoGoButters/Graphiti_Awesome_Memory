"""
Family layer: makes a parent profile see its children's memories as one.

Graphiti keeps each memory (group) a separate graph: the same thing mentioned
in two memories is two unlinked entities, and a new fact in one memory never
closes an outdated fact in another. For a parent profile that reads several
memories this layer adds:

* SAME_AS links between entities of one family that name the same thing
  (equal normalized names, or near-identical name embeddings);
* search expansion: facts connected to the linked counterparts of the top
  hits are reranked together with the hits;
* family invalidation: when a new fact in one memory contradicts a fact in
  another memory of the family, the old fact gets ``family_invalid_at``.
  Only the parent's (multi-memory) view hides it; the child memory itself
  is unchanged.
"""
import json
import logging
import re
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.services.graphiti_client import graphiti_client
from app.services.platform import store

logger = logging.getLogger(__name__)

SAME_AS_COSINE = 0.975  # near-identical names on their own
SAME_AS_COSINE_CONTAINED = 0.95  # when one name contains the other ("n8n" / "n8n_app")


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def same_thing(a: str, b: str, score: float) -> bool:
    """Embedding match guard: versions differ by digits ("xray 26.3" vs "xray 26.7"), models by a word."""
    na, nb = _norm(a), _norm(b)
    if re.findall(r"\d+", na) != re.findall(r"\d+", nb):
        return False
    if score >= SAME_AS_COSINE:
        return True
    return score >= SAME_AS_COSINE_CONTAINED and (na in nb or nb in na)


async def family_groups(group_id: str) -> List[str]:
    """All groups of the family the group belongs to (itself only if none)."""
    profile = await store.get_by_group(group_id)
    if not profile:
        return [group_id]
    root = await store.get_profile(profile["parent_id"]) if profile.get("parent_id") else profile
    if not root:
        return [group_id]
    children = await store.children(root["id"])
    return [root["group_id"]] + [c["group_id"] for c in children]


async def link_entities(groups: List[str], entity_uuids: Optional[List[str]] = None) -> int:
    """SAME_AS between entities of different groups of one family. Returns links created."""
    if len(groups) < 2:
        return 0
    driver = graphiti_client._driver
    scope = "AND a.uuid IN $ents" if entity_uuids is not None else ""
    created = 0
    by_name = await driver.execute_query(
        f"""
        MATCH (a:Entity) WHERE a.group_id IN $groups {scope}
        WITH a, toLower(trim(a.name)) AS key
        MATCH (b:Entity) WHERE b.group_id IN $groups AND b.group_id <> a.group_id
          AND toLower(trim(b.name)) = key AND a.uuid < b.uuid
        MERGE (a)-[s:SAME_AS]-(b)
        ON CREATE SET s.method = 'name', s.score = 1.0, s.created_at = datetime(), s.new = true
        WITH s WHERE s.new = true REMOVE s.new
        RETURN count(s) AS n
        """,
        groups=groups, ents=entity_uuids or [],
    )
    created += by_name.records[0]["n"] if by_name.records else 0
    if entity_uuids is None:
        # Vectors need every embedding of the family: nightly only, not per episode
        created += await _link_by_vector(groups, None)
    return created


async def _link_by_vector(groups: List[str], entity_uuids: Optional[List[str]]) -> int:
    """Near-identical name embeddings across groups (cosine in numpy: Cypher is far too slow)."""
    import numpy as np

    driver = graphiti_client._driver
    res = await driver.execute_query(
        """
        MATCH (n:Entity) WHERE n.group_id IN $groups AND n.name_embedding IS NOT NULL
        RETURN n.uuid AS uuid, n.group_id AS g, n.name AS name, n.name_embedding AS v
        """,
        groups=groups,
    )
    rows = [r for r in res.records if r["v"]]
    if not rows:
        return 0
    dim = max(set(len(r["v"]) for r in rows), key=[len(r["v"]) for r in rows].count)
    rows = [r for r in rows if len(r["v"]) == dim]
    uuids = [r["uuid"] for r in rows]
    names = [r["name"] for r in rows]
    group_of = np.array([groups.index(r["g"]) for r in rows])
    m = np.asarray([r["v"] for r in rows], dtype=np.float32)
    m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
    if entity_uuids is not None:
        wanted = set(entity_uuids)
        src = np.array([i for i, u in enumerate(uuids) if u in wanted], dtype=int)
    else:
        src = np.arange(len(uuids))
    pairs = []
    for start in range(0, len(src), 512):
        idx = src[start:start + 512]
        sims = m[idx] @ m.T
        for row, i in enumerate(idx):
            sims[row, group_of == group_of[i]] = 0  # only across memories
        hit_r, hit_c = np.nonzero(sims >= SAME_AS_COSINE_CONTAINED)
        for r_, c_ in zip(hit_r, hit_c):
            if not same_thing(names[idx[r_]], names[c_], float(sims[r_, c_])):
                continue
            a, b = uuids[idx[r_]], uuids[c_]
            pairs.append({"a": min(a, b), "b": max(a, b), "score": float(sims[r_, c_])})
    if not pairs:
        return 0
    res = await driver.execute_query(
        """
        UNWIND $pairs AS p
        MATCH (a:Entity {uuid: p.a}), (b:Entity {uuid: p.b})
        MERGE (a)-[s:SAME_AS]-(b)
        ON CREATE SET s.method = 'embedding', s.score = p.score, s.created_at = datetime(), s.new = true
        WITH s WHERE s.new = true REMOVE s.new
        RETURN count(s) AS n
        """,
        pairs=pairs,
    )
    return res.records[0]["n"] if res.records else 0


async def link_all() -> Dict[str, int]:
    """Nightly: link every family that has children."""
    report = {}
    for p in await store.list_profiles():
        if p.get("parent_id"):
            continue
        groups = await family_groups(p["group_id"])
        if len(groups) > 1:
            try:
                report[p["group_id"]] = await link_entities(groups)
            except Exception as e:
                logger.error(f"SAME_AS linking failed for {p['group_id']}: {e}")
    return report


async def expand_search(query: str, facts: List[Dict[str, Any]], hits, groups: List[str], limit: int,
                        name_of) -> List[Dict[str, Any]]:
    """Add facts reachable through SAME_AS from the top hits, reranked with them."""
    if len(groups) < 2 or not hits or not settings.USE_RERANKER:
        return facts
    nodes = []
    for h in hits[:5]:
        md = h.metadata or {}
        nodes += [md.get("source_node_uuid"), md.get("target_node_uuid")]
    nodes = [n for n in nodes if n]
    seen = [h.uuid for h in hits]
    res = await graphiti_client._driver.execute_query(
        """
        MATCH (n:Entity)-[:SAME_AS]-(m:Entity)
        WHERE n.uuid IN $nodes AND m.group_id IN $groups
        MATCH (m)-[r:RELATES_TO]-(:Entity)
        WHERE r.group_id IN $groups AND r.invalid_at IS NULL AND r.family_invalid_at IS NULL
          AND (r.expired_at IS NULL OR r.expired_at.year = 9999) AND NOT r.uuid IN $seen
        RETURN DISTINCT r.uuid AS uuid, r.fact AS fact, r.group_id AS g, r.created_at AS created_at,
               r.valid_at AS valid_at
        LIMIT 40
        """,
        nodes=nodes, groups=groups, seen=seen,
    )
    extra = [dict(r) for r in res.records]
    if not extra:
        return facts
    try:
        ranked = await graphiti_client.client.cross_encoder.rank(query, [e["fact"] for e in extra])
    except Exception as e:
        logger.warning(f"Family expansion rerank failed: {e}")
        return facts
    floor = min((f["score"] for f in facts), default=0.0) if len(facts) >= limit else 0.0
    by_fact = {e["fact"]: e for e in extra}
    added = []
    for fact, score in ranked:
        e = by_fact.get(fact)
        if e and score > floor and score >= settings.SEARCH_MIN_SCORE:
            added.append({
                "fact": fact, "score": round(float(score), 3), "memory": name_of(e["g"]),
                "created_at": e["created_at"].to_native().isoformat() if e["created_at"] is not None else None,
                "valid_at": str(e["valid_at"]) if e["valid_at"] is not None else None,
                "invalid_at": None, "stale": False, "via": "same_as",
            })
    merged = sorted(facts + added, key=lambda f: f["score"], reverse=True)
    return merged[:limit]


FAMILY_JUDGE = """New facts were just added to one memory. Older facts below come from OTHER memories of
the same person and mention the same things. Which older facts can no longer be true because of the
new facts (a value changed, a thing was replaced, removed, moved, ended)? Additional details, later
events, other aspects and past events are NOT contradictions.

New facts:
{new}

Older facts:
{old}

Answer JSON only: {{"outdated": [<numbers of older facts that are no longer true>]}}"""


async def check_episode(group_id: str, episode_name: str) -> int:
    """Family invalidation for one processed episode. Returns facts marked."""
    groups = await family_groups(group_id)
    if len(groups) < 2:
        return 0
    driver = graphiti_client._driver
    res = await driver.execute_query(
        """
        MATCH (e:Episodic {name: $name, group_id: $g})
        MATCH (a:Entity)-[r:RELATES_TO]->(b:Entity) WHERE r.uuid IN e.entity_edges
        RETURN r.uuid AS uuid, r.fact AS fact, a.uuid AS a, b.uuid AS b
        """,
        name=episode_name, g=group_id,
    )
    new = [dict(r) for r in res.records]
    if not new:
        return 0
    entities = list({x for r in new for x in (r["a"], r["b"])})
    await link_entities(groups, entities)
    cand = await driver.execute_query(
        """
        MATCH (n:Entity)-[:SAME_AS]-(m:Entity)
        WHERE n.uuid IN $ents AND m.group_id IN $groups AND m.group_id <> $g
        MATCH (m)-[r:RELATES_TO]-(:Entity)
        WHERE r.group_id <> $g AND r.invalid_at IS NULL AND r.family_invalid_at IS NULL
          AND (r.expired_at IS NULL OR r.expired_at.year = 9999)
        RETURN DISTINCT r.uuid AS uuid, r.fact AS fact LIMIT 20
        """,
        ents=entities, groups=groups, g=group_id,
    )
    old = [dict(r) for r in cand.records]
    if not old:
        return 0
    prompt = FAMILY_JUDGE.format(
        new="\n".join(f"- {r['fact']}" for r in new[:15]),
        old="\n".join(f"{i}. {r['fact']}" for i, r in enumerate(old)),
    )
    try:
        from openai import AsyncOpenAI

        client = AsyncOpenAI(base_url=settings.LLM_BASE_URL, api_key=settings.LLM_API_KEY or "none",
                             timeout=90, max_retries=1)
        resp = await client.chat.completions.create(
            model=settings.LLM_EDGE_MODEL or settings.LLM_MODEL,
            messages=[{"role": "user", "content": prompt}], temperature=0,
            response_format={"type": "json_object"},
        )
        raw = resp.choices[0].message.content or ""
        data = json.JSONDecoder().decode(raw[raw.find("{"): raw.rfind("}") + 1])
        idx = [int(i) for i in data.get("outdated", []) if 0 <= int(i) < len(old)]
    except Exception as e:
        logger.warning(f"Family invalidation check failed for {episode_name}: {e}")
        return 0
    if not idx:
        return 0
    await driver.execute_query(
        """
        UNWIND $uuids AS u
        MATCH ()-[r:RELATES_TO {uuid: u}]->()
        SET r.family_invalid_at = datetime(), r.family_invalidated_by = $by
        """,
        uuids=[old[i]["uuid"] for i in idx], by=episode_name,
    )
    logger.info(f"Family invalidation: {len(idx)} facts outdated by {episode_name}")
    return len(idx)
