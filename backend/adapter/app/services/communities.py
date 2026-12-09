"""
Communities: topic clusters of a group's entity graph with LLM summaries.

All LLM work here goes to the fast model (LLM_FAST_MODEL) only.

Full build (first build, then every COMMUNITY_FULL_REBUILD_DAYS if the group
got new episodes): label propagation over RELATES_TO; clusters smaller than
COMMUNITY_MIN_SIZE are merged into the cluster most of their neighbours belong
to or left unassigned; each cluster is summarised map-reduce style (top
COMMUNITY_SUMMARY_MAX_MEMBERS members by degree). Clusters are staged as
:CommunityDraft nodes so a build can span several nights under the LLM budget;
once every draft is summarised they replace the group's Community nodes in one
transaction, so search never sees a half-built set.

Incremental update (nightly, no full rebuild):
1. unassigned entities join the community most of their neighbours belong to (no LLM);
2. connected groups of leftover entities (>= COMMUNITY_MIN_SIZE) become new communities;
3. a community whose members changed since its summary_at (new members, or
   members mentioned by newer episodes) folds the changed members into its
   summary: one call per COMMUNITY_UPDATE_BATCH members, name kept. If it grew
   by more than COMMUNITY_RESUMMARY_GROWTH since its last full summary, the
   summary and name are rebuilt from scratch instead;
4. communities left without members are dropped.

State per group lives in Neo4j (:CommunityState), so restarts lose nothing.
"""

import asyncio
import logging
import re
import time
import uuid as uuid_lib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from graphiti_core.utils.maintenance import community_operations as _community_ops
from graphiti_core.utils.text_utils import MAX_SUMMARY_CHARS, truncate_at_sentence

from app.core.config import settings

logger = logging.getLogger(__name__)

MEMBER_TEXT_CHARS = 600
BATCH_TEXT_CHARS = 300


class LLMBudget:
    """Fast-model calls allowed in one run (None = unlimited)."""

    def __init__(self, limit: Optional[int]):
        self.limit = limit if limit else None
        self.used = 0

    def allows(self, cost: int) -> bool:
        # The first unit of a run always fits, so nothing starves forever
        return self.limit is None or self.used == 0 or self.used + cost <= self.limit

    @property
    def exhausted(self) -> bool:
        return self.limit is not None and self.used >= self.limit


def plan_clusters(
    projection: Dict[str, List[Any]], min_size: int
) -> Tuple[List[List[str]], List[str]]:
    """
    Label propagation, then members of clusters below min_size move to the large
    cluster most of their neighbours are in. Returns (clusters, unassigned).
    """
    clusters = _community_ops.label_propagation(projection)
    large = [c for c in clusters if len(c) >= min_size]
    owner = {u: i for i, c in enumerate(large) for u in c}
    unassigned: List[str] = []
    for cluster in clusters:
        if len(cluster) >= min_size:
            continue
        for u in cluster:
            votes: Dict[int, int] = defaultdict(int)
            for neighbor in projection.get(u, []):
                idx = owner.get(neighbor.node_uuid)
                if idx is not None:
                    votes[idx] += neighbor.edge_count
            if votes:
                best = max(votes.items(), key=lambda kv: (kv[1], -kv[0]))[0]
                large[best].append(u)
            else:
                unassigned.append(u)
    return large, unassigned


def _member_text(name: Optional[str], summary: Optional[str], limit: int) -> str:
    name = (name or "").strip()
    summary = (summary or "").strip()
    text = f"{name}: {summary}" if summary else name
    return text[:limit]


def _member_body(member: str) -> str:
    """Drop the "Name: " prefix; with several members the names repeat otherwise."""
    _, _, body = member.partition(": ")
    return (body or member).strip()


def _topic_name(texts: List[str], fallback: str) -> str:
    """A readable topic name from the members: the first that is not a bare id."""
    for member in texts:
        name = member.split(":", 1)[0].strip()
        if 3 <= len(name) <= 60 and any(ch.isalpha() for ch in name) and not name.isdigit():
            return name
    return fallback


_LANG_NAMES = {
    "ru": "Russian", "en": "English", "de": "German", "fi": "Finnish", "fr": "French",
    "es": "Spanish", "it": "Italian", "pl": "Polish", "uk": "Ukrainian", "et": "Estonian",
}

_SUMMARY_PROMPT = """You merge notes into one information-dense paragraph.

Language: write in {language}. Do not translate names, IP addresses, version numbers,
file paths or command names.
Rules: keep concrete facts, numbers and dates; drop repetitions; no preamble, no
meta-words ("this summary", "the text describes"); at most {chars} characters.

Notes:
{notes}

Reply with the paragraph only."""

_NAME_PROMPT = """Name the topic of the notes below.

Language: {language}.
Format: a short noun phrase, 2 to 6 words, no final period.
Never start with "The summary", "This", "Summary", "Описание", "Тема", "Сводка".
Prefer the concrete subject (service, host, project, person), not the activity.

Notes:
{notes}

Reply with the name only, in {language}."""

_CYRILLIC = re.compile(r"[а-яё]", re.I)
_LATIN = re.compile(r"[a-z]", re.I)


def _clean_reply(text: str) -> str:
    """The proxy may return the answer wrapped in JSON (extraction-style schema)."""
    import json as _json

    text = (text or "").strip()
    if text.startswith("{"):
        try:
            data = _json.loads(text)
        except Exception:
            return text
        for key in ("name", "title", "summary", "text", "answer", "description"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in data.values():
            if isinstance(value, str) and value.strip():
                return value.strip()
    return text


def _language_ok(text: str, language: str) -> bool:
    """Russian text may legitimately keep Latin product names; require Russian prose."""
    if language != "ru":
        return True
    cyr_words = [w for w in re.findall(r"[а-яё]{3,}", (text or "").lower())]
    return _language_share(text) >= 0.2 or len(cyr_words) >= 2


def _language_share(text: str) -> float:
    cyr = len(_CYRILLIC.findall(text))
    lat = len(_LATIN.findall(text))
    return cyr / (cyr + lat) if (cyr + lat) else 1.0


def detect_language(*texts: str) -> str:
    """'ru' when the text is mostly Cyrillic, otherwise 'en'.

    Product and host names stay Latin, so Russian prose is recognised even when a
    third of the words are English identifiers.
    """
    joined = " ".join(t for t in texts if t)
    cyr_words = re.findall(r"[а-яё]{3,}", joined.lower())
    if _language_share(joined) >= 0.5:
        return "ru"
    return "ru" if _language_share(joined) >= 0.3 and len(cyr_words) >= 2 else "en"


class CommunityService:
    def __init__(self, driver, llm_client, embedder, text_llm=None, model: str = ""):
        self.driver = driver
        self.llm = llm_client
        # Raw OpenAI-compatible client: summaries and names are plain text, and the
        # graphiti client always parses a JSON object out of the reply.
        self.text_llm = text_llm
        self.model = model
        # offline: skip model calls and build topic text from the members themselves
        self.offline = False
        self._language: Dict[str, Tuple[str, float]] = {}
        self.embedder = embedder
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(max(1, settings.COMMUNITY_LLM_CONCURRENCY))
        self._budget = LLMBudget(None)
        self.last_run: Dict[str, Any] = {}

    async def _q(self, query: str, **params):
        result = await self.driver.execute_query(query, **params, database_="neo4j")
        return result.records

    # ------------------------------------------------------------------
    # LLM primitives (fast model, counted against the run budget)
    # ------------------------------------------------------------------

    async def language(self, group_id: str, sample_texts: Optional[List[str]] = None) -> str:
        """Language of a memory: the setting, or what its records mostly use."""
        if settings.MEMORY_LANGUAGE and settings.MEMORY_LANGUAGE != "auto":
            return settings.MEMORY_LANGUAGE
        cached = self._language.get(group_id)
        if cached and time.time() - cached[1] < 600:
            return cached[0]
        texts = sample_texts or []
        if not texts:
            try:
                records = await self._q(
                    "MATCH (e:Episodic {group_id: $g}) RETURN e.content AS c "
                    "ORDER BY e.created_at DESC LIMIT 25", g=group_id
                )
                texts = [r["c"] or "" for r in records]
            except Exception:
                texts = []
        lang = detect_language(*texts)
        self._language[group_id] = (lang, time.time())
        return lang

    async def _text(self, prompt: str, fallback: str, language: str, max_tokens: int = 1200,
                    timeout: float = 8.0) -> str:
        """One plain-text completion, retried once when the language is ignored."""
        if self.text_llm is None or self.offline:
            return fallback
        async with self._sem:
            for attempt in (1, 2):
                self._budget.used += 1
                try:
                    response = await asyncio.wait_for(
                        self.text_llm.chat.completions.create(
                            model=self.model,
                            messages=[{"role": "user", "content": prompt}],
                            max_tokens=max_tokens,
                            temperature=0.2,
                        ),
                        timeout=timeout,
                    )
                    text = (response.choices[0].message.content or "").strip()
                except asyncio.TimeoutError:
                    logger.warning("Community text generation timed out")
                    return fallback
                except Exception as e:
                    logger.warning(f"Community text generation failed ({type(e).__name__})")
                    text = ""
                text = _clean_reply(text).strip('"').strip("«»")
                if text and _language_ok(text, language):
                    return text
                if text:
                    logger.info(f"Community text ignored (language): {text[:80]!r}")
                if attempt == 1:
                    prompt += ("\n\nIMPORTANT: the whole answer must be in "
                               f"{_LANG_NAMES.get(language, language)}, no English words.")
            return fallback

    async def _pair(self, left: str, right: str, language: str = "ru") -> str:
        if self.text_llm is None:
            # No raw client (tests, custom wiring): keep graphiti's own prompt
            async with self._sem:
                self._budget.used += 1
                try:
                    return await _community_ops.summarize_pair(self.llm, (left, right))
                except Exception as e:
                    logger.warning(f"Community summarize_pair failed, concatenating: {type(e).__name__}")
                    return truncate_at_sentence(f"{left} {right}", MAX_SUMMARY_CHARS)
        prompt = _SUMMARY_PROMPT.format(language=_LANG_NAMES.get(language, language),
                                        chars=MAX_SUMMARY_CHARS, notes=f"- {left}\n- {right}")
        merged = await self._text(prompt, truncate_at_sentence(f"{left} {right}", MAX_SUMMARY_CHARS),
                                  language)
        return truncate_at_sentence(merged, MAX_SUMMARY_CHARS)

    async def _name(self, summary: str, fallback: str, language: str = "ru") -> str:
        if self.text_llm is None or self.offline:
            if self.offline:
                return fallback

            async with self._sem:
                self._budget.used += 1
                try:
                    name = await _community_ops.generate_summary_description(self.llm, summary)
                except Exception as e:
                    logger.warning(f"Community name generation failed: {type(e).__name__}")
                    name = ""
            return (name or fallback).strip()[:200]
        prompt = _NAME_PROMPT.format(language=_LANG_NAMES.get(language, language), notes=summary[:2000])
        # The free model spends part of the budget on reasoning: a short cap
        # returns an empty message, so names get a wide one and are trimmed after.
        name = await self._text(prompt, fallback, language, max_tokens=600)
        name = name.strip().strip('"').strip("«»").rstrip(".")
        bad_start = ("the summary", "this summary", "summary", "описание", "сводка", "тема:")
        if not name or name.lower().startswith(bad_start) or len(name) > 120:
            name = fallback
        return name[:200]

    async def _embed(self, name: str) -> Optional[List[float]]:
        try:
            return await self.embedder.create(input_data=[name.replace("\n", " ")])
        except Exception as e:
            logger.warning(f"Community name embedding failed: {e}")
            return None

    async def _summarize(self, texts: List[str], language: str = "ru") -> str:
        """One call over the leading members when we own the text client.

        The old map-reduce made len(texts) - 1 calls per topic, which a slow or
        rate-limited model turns into hours. The first members carry the topic
        (they are ordered by connectivity), so one call is enough. Without a raw
        client (tests, custom wiring) graphiti's own prompts are used as before.
        """
        members = [t for t in texts if t]
        if not members:
            return ""
        bodies = [_member_body(m) for m in members[:5]]
        fallback = truncate_at_sentence("; ".join(b for b in bodies if b), MAX_SUMMARY_CHARS)
        if self.offline:
            return fallback
        if self.text_llm is None:
            summaries = list(members)
            while len(summaries) > 1:
                odd = summaries.pop() if len(summaries) % 2 else None
                half = len(summaries) // 2
                merged = await asyncio.gather(
                    *[self._pair(a, b, language) for a, b in zip(summaries[:half], summaries[half:])]
                )
                summaries = list(merged) + ([odd] if odd is not None else [])
            return truncate_at_sentence(summaries[0], MAX_SUMMARY_CHARS)
        prompt = _SUMMARY_PROMPT.format(
            language=_LANG_NAMES.get(language, language), chars=MAX_SUMMARY_CHARS,
            notes="\n".join(f"- {t}" for t in members[:10]),
        )
        merged = await self._text(prompt, fallback, language, timeout=8)
        return truncate_at_sentence(merged, MAX_SUMMARY_CHARS)

    async def _describe(self, texts: List[str], language: str = "ru") -> Tuple[str, str, Optional[List[float]]]:
        """Summary, name and name embedding for a set of member texts."""
        summary = await self._summarize(texts, language)
        fallback = _topic_name(texts, "Community") if texts else "Community"
        name = await self._name(summary, fallback, language)
        return summary, name, await self._embed(name)

    @staticmethod
    def _summary_cost(members: int) -> int:
        # one summary call + one name call per community
        return 2

    # ------------------------------------------------------------------
    # Graph reads
    # ------------------------------------------------------------------

    async def _projection(self, group_id: str, unassigned_only: bool = False):
        member_filter = (
            "AND NOT EXISTS { (:Community)-[:HAS_MEMBER]->(n) }" if unassigned_only else ""
        )
        neighbor_filter = (
            "AND NOT EXISTS { (:Community)-[:HAS_MEMBER]->(m) }" if unassigned_only else ""
        )
        records = await self._q(
            f"""
            MATCH (n:Entity {{group_id: $g}})
            WHERE true {member_filter}
            OPTIONAL MATCH (n)-[e:RELATES_TO]-(m:Entity {{group_id: $g}})
            WHERE m <> n {neighbor_filter}
            WITH n, m, count(e) AS c
            RETURN n.uuid AS uuid,
                   collect(CASE WHEN m IS NULL THEN null
                           ELSE {{uuid: m.uuid, count: c}} END) AS nbrs
            """,
            g=group_id,
        )
        return {
            r["uuid"]: [
                _community_ops.Neighbor(node_uuid=x["uuid"], edge_count=x["count"])
                for x in r["nbrs"]
            ]
            for r in records
        }

    async def _texts_for(self, group_id: str, uuids: List[str], limit: int) -> List[str]:
        records = await self._q(
            """
            MATCH (n:Entity {group_id: $g}) WHERE n.uuid IN $uuids
            WITH n, COUNT { (n)-[:RELATES_TO]-(:Entity) } AS degree
            ORDER BY degree DESC, n.uuid
            LIMIT $limit
            RETURN n.name AS name, n.summary AS summary
            """,
            g=group_id,
            uuids=uuids,
            limit=limit,
        )
        return [_member_text(r["name"], r["summary"], MEMBER_TEXT_CHARS) for r in records]

    async def _state(self, group_id: str) -> Dict[str, Any]:
        records = await self._q(
            """
            OPTIONAL MATCH (s:CommunityState {group_id: $g})
            OPTIONAL MATCH (c:Community {group_id: $g})
            WITH s, count(c) AS communities
            OPTIONAL MATCH (e:Episodic {group_id: $g})
            RETURN s.full_built_at AS full_built_at, s.build_id AS build_id,
                   s.build_started_at AS build_started_at,
                   communities, max(e.created_at) AS last_episode
            """,
            g=group_id,
        )
        r = records[0] if records else None
        return dict(r) if r else {}

    async def groups(self) -> List[str]:
        records = await self._q(
            "MATCH (n:Entity) WHERE n.group_id IS NOT NULL RETURN DISTINCT n.group_id AS g"
        )
        return sorted(r["g"] for r in records)

    @staticmethod
    def _as_datetime(value) -> Optional[datetime]:
        if value is None:
            return None
        return value.to_native() if hasattr(value, "to_native") else value

    def full_build_due(self, state: Dict[str, Any], now: datetime) -> bool:
        if state.get("build_id"):
            return True  # unfinished build continues
        built = self._as_datetime(state.get("full_built_at"))
        if built is None:
            return True
        last_episode = self._as_datetime(state.get("last_episode"))
        stale = now - built >= timedelta(days=settings.COMMUNITY_FULL_REBUILD_DAYS)
        return stale and last_episode is not None and last_episode > built

    # ------------------------------------------------------------------
    # Full build (staged, resumable)
    # ------------------------------------------------------------------

    async def _start_full_build(self, group_id: str) -> str:
        projection = await self._projection(group_id)
        clusters, unassigned = plan_clusters(projection, settings.COMMUNITY_MIN_SIZE)
        build_id = str(uuid_lib.uuid4())
        await self._q(
            "MATCH (d:CommunityDraft {group_id: $g}) DETACH DELETE d", g=group_id
        )
        drafts = [{"uuid": str(uuid_lib.uuid4()), "members": c} for c in clusters]
        await self._q(
            """
            UNWIND $drafts AS d
            CREATE (:CommunityDraft {uuid: d.uuid, group_id: $g, build_id: $b,
                                     members: d.members, size: size(d.members), done: false})
            """,
            drafts=drafts,
            g=group_id,
            b=build_id,
        )
        await self._q(
            """
            MERGE (s:CommunityState {group_id: $g})
            SET s.build_id = $b, s.build_started_at = datetime()
            """,
            g=group_id,
            b=build_id,
        )
        logger.info(
            f"Community build {build_id} for {group_id}: {len(clusters)} clusters, "
            f"{len(unassigned)} entities left unassigned"
        )
        return build_id

    async def _continue_full_build(self, group_id: str, build_id: str) -> Dict[str, Any]:
        pending = await self._q(
            """
            MATCH (d:CommunityDraft {group_id: $g, build_id: $b, done: false})
            RETURN d.uuid AS uuid, d.members AS members
            ORDER BY d.size DESC
            """,
            g=group_id,
            b=build_id,
        )
        done = 0
        for record in pending:
            cost = self._summary_cost(len(record["members"])) + 1
            if not self._budget.allows(cost):
                continue
            texts = await self._texts_for(
                group_id, record["members"], settings.COMMUNITY_SUMMARY_MAX_MEMBERS
            )
            language = await self.language(group_id, texts)
            summary, name, embedding = (
                await self._describe(texts, language) if texts else ("", "", None)
            )
            if texts and embedding is None:
                continue  # stays pending: a swap must never drop a cluster on a transient failure
            await self._q(
                """
                MATCH (d:CommunityDraft {uuid: $u})
                SET d.done = true, d.summary = $summary, d.name = $name,
                    d.name_embedding = $emb, d.summary_at = datetime(),
                    d.summary_members = size(d.members)
                """,
                u=record["uuid"],
                summary=summary,
                name=name,
                emb=embedding,
            )
            done += 1
        remaining = len(pending) - done
        if remaining == 0:
            await self._swap(group_id, build_id)
        return {"drafts_done": done, "drafts_remaining": remaining, "swapped": remaining == 0}

    async def _swap(self, group_id: str, build_id: str) -> None:
        """Replace the group's communities with the finished drafts in one transaction."""
        await self._q(
            """
            OPTIONAL MATCH (old:Community {group_id: $g})
            WITH collect(old) AS olds
            FOREACH (o IN olds | DETACH DELETE o)
            WITH 1 AS one
            MATCH (d:CommunityDraft {group_id: $g, build_id: $b, done: true})
            WHERE d.name_embedding IS NOT NULL AND d.summary <> ''
            CREATE (c:Community {uuid: d.uuid, group_id: $g, name: d.name, summary: d.summary,
                                 created_at: d.summary_at, summary_at: d.summary_at,
                                 summary_members: d.summary_members})
            WITH c, d
            CALL db.create.setNodeVectorProperty(c, "name_embedding", d.name_embedding)
            WITH c, d
            UNWIND d.members AS mu
            MATCH (n:Entity {uuid: mu, group_id: $g})
            CREATE (c)-[:HAS_MEMBER {uuid: randomUUID(), group_id: $g, created_at: d.summary_at}]->(n)
            """,
            g=group_id,
            b=build_id,
        )
        await self._q(
            "MATCH (d:CommunityDraft {group_id: $g}) DETACH DELETE d", g=group_id
        )
        await self._q(
            """
            MATCH (s:CommunityState {group_id: $g})
            SET s.full_built_at = datetime()
            REMOVE s.build_id, s.build_started_at
            """,
            g=group_id,
        )
        logger.info(f"Community build {build_id} for {group_id} swapped in")

    # ------------------------------------------------------------------
    # Incremental update
    # ------------------------------------------------------------------

    async def _assign_unassigned(self, group_id: str) -> int:
        """Unassigned entities join their neighbours' plurality community (no LLM)."""
        total = 0
        for _ in range(2):  # second pass lets a new member pull in its neighbours
            records = await self._q(
                """
                MATCH (n:Entity {group_id: $g})
                WHERE NOT EXISTS { (:Community)-[:HAS_MEMBER]->(n) }
                MATCH (n)-[r:RELATES_TO]-(:Entity {group_id: $g})<-[:HAS_MEMBER]-(c:Community {group_id: $g})
                WITH n, c, count(r) AS w
                ORDER BY w DESC, c.uuid
                WITH n, collect(c)[0] AS best
                CREATE (best)-[:HAS_MEMBER {uuid: randomUUID(), group_id: $g, created_at: datetime()}]->(n)
                RETURN count(*) AS assigned
                """,
                g=group_id,
            )
            assigned = records[0]["assigned"] if records else 0
            total += assigned
            if not assigned:
                break
        return total

    async def _new_from_leftovers(self, group_id: str) -> int:
        projection = await self._projection(group_id, unassigned_only=True)
        clusters = [
            c
            for c in _community_ops.label_propagation(projection)
            if len(c) >= settings.COMMUNITY_MIN_SIZE
        ]
        created = 0
        for cluster in sorted(clusters, key=len, reverse=True):
            if not self._budget.allows(self._summary_cost(len(cluster)) + 1):
                continue
            texts = await self._texts_for(group_id, cluster, settings.COMMUNITY_SUMMARY_MAX_MEMBERS)
            if not texts:
                continue
            summary, name, embedding = await self._describe(texts)
            if embedding is None:
                continue
            now = datetime.now(timezone.utc)
            await self._q(
                """
                CREATE (c:Community {uuid: $u, group_id: $g, name: $name, summary: $summary,
                                     created_at: $now, summary_at: $now,
                                     summary_members: size($members)})
                WITH c
                CALL db.create.setNodeVectorProperty(c, "name_embedding", $emb)
                WITH c
                UNWIND $members AS mu
                MATCH (n:Entity {uuid: mu, group_id: $g})
                CREATE (c)-[:HAS_MEMBER {uuid: randomUUID(), group_id: $g, created_at: $now}]->(n)
                """,
                u=str(uuid_lib.uuid4()),
                g=group_id,
                name=name,
                summary=summary,
                now=now,
                members=cluster,
                emb=embedding,
            )
            created += 1
        return created

    async def _changed_communities(self, group_id: str) -> List[Dict[str, Any]]:
        records = await self._q(
            """
            MATCH (c:Community {group_id: $g})
            WITH c, coalesce(c.summary_at, c.created_at) AS since
            MATCH (c)-[m:HAS_MEMBER]->(n:Entity)
            WITH c, since, n,
                 (m.created_at > since OR EXISTS {
                     MATCH (e:Episodic {group_id: $g})-[:MENTIONS]->(n)
                     WHERE e.created_at > since
                 }) AS changed
            WITH c, count(n) AS members,
                 collect(CASE WHEN changed THEN n.uuid END) AS changed_uuids
            WHERE size(changed_uuids) > 0
            RETURN c.uuid AS uuid, c.summary AS summary, members,
                   coalesce(c.summary_members, members - size(changed_uuids)) AS base,
                   changed_uuids
            ORDER BY size(changed_uuids) DESC
            """,
            g=group_id,
        )
        return [dict(r) for r in records]

    async def _refresh(self, group_id: str, community: Dict[str, Any]) -> Optional[str]:
        """Fold changed members into one community. Returns 'resummary', 'update' or None."""
        started = datetime.now(timezone.utc)
        members = community["members"]
        base = max(int(community["base"] or 0), 1)
        growth = (members - base) / base
        if growth > settings.COMMUNITY_RESUMMARY_GROWTH:
            if not self._budget.allows(self._summary_cost(members) + 1):
                return None
            records = await self._q(
                "MATCH (:Community {uuid: $c})-[:HAS_MEMBER]->(n:Entity) RETURN collect(n.uuid) AS u",
                c=community["uuid"],
            )
            uuids = records[0]["u"] if records else []
            texts = await self._texts_for(group_id, uuids, settings.COMMUNITY_SUMMARY_MAX_MEMBERS)
            summary, name, embedding = await self._describe(texts)
            if embedding is None:
                return None
            await self._q(
                """
                MATCH (c:Community {uuid: $c})
                SET c.summary = $summary, c.name = $name, c.summary_at = $at,
                    c.summary_members = $members
                WITH c
                CALL db.create.setNodeVectorProperty(c, "name_embedding", $emb)
                """,
                c=community["uuid"],
                summary=summary,
                name=name,
                at=started,
                members=members,
                emb=embedding,
            )
            return "resummary"

        batch = max(1, settings.COMMUNITY_UPDATE_BATCH)
        changed = community["changed_uuids"]
        cost = -(-len(changed) // batch)
        if not self._budget.allows(cost):
            return None
        texts = await self._texts_for(group_id, changed, len(changed))
        summary = community["summary"] or ""
        for i in range(0, len(texts), batch):
            chunk = "\n".join(t[:BATCH_TEXT_CHARS] for t in texts[i : i + batch])
            summary = await self._pair(summary, chunk) if summary else chunk
        await self._q(
            "MATCH (c:Community {uuid: $c}) SET c.summary = $summary, c.summary_at = $at",
            c=community["uuid"],
            summary=truncate_at_sentence(summary, MAX_SUMMARY_CHARS),
            at=started,
        )
        return "update"

    async def _incremental(self, group_id: str) -> Dict[str, Any]:
        report: Dict[str, Any] = {"assigned": await self._assign_unassigned(group_id)}
        report["created"] = await self._new_from_leftovers(group_id)
        updated = resummarized = deferred = 0
        for community in await self._changed_communities(group_id):
            outcome = await self._refresh(group_id, community)
            if outcome == "update":
                updated += 1
            elif outcome == "resummary":
                resummarized += 1
            else:
                deferred += 1
        records = await self._q(
            """
            MATCH (c:Community {group_id: $g})
            WHERE NOT EXISTS { (c)-[:HAS_MEMBER]->(:Entity) }
            DETACH DELETE c
            RETURN count(*) AS dropped
            """,
            g=group_id,
        )
        report.update(
            updated=updated,
            resummarized=resummarized,
            deferred=deferred,
            dropped=records[0]["dropped"] if records else 0,
        )
        return report

    # ------------------------------------------------------------------
    # Entry points
    # ------------------------------------------------------------------

    async def run(
        self, budget: Optional[int] = None, group_ids: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Nightly pass: incremental update of groups that already had a full
        build, then full builds that are due (new, weekly-stale or unfinished)
        with what is left of the budget.
        """
        async with self._lock:
            self._budget = LLMBudget(budget)
            now = datetime.now(timezone.utc)
            report: Dict[str, Any] = {
                "started_at": now.isoformat(),
                "budget": budget or None,
                "groups": {},
            }
            self.last_run = {**report, "status": "running"}
            groups = group_ids or await self.groups()
            states = {g: await self._state(g) for g in groups}
            for g in groups:
                if states[g].get("full_built_at"):
                    try:
                        report["groups"][g] = {"incremental": await self._incremental(g)}
                    except Exception as e:
                        logger.error(f"Incremental communities failed for {g}: {e}", exc_info=True)
                        report["groups"][g] = {"incremental_error": str(e)[:300]}
            for g in groups:
                if self._budget.exhausted or not self.full_build_due(states[g], now):
                    continue
                try:
                    build_id = states[g].get("build_id") or await self._start_full_build(g)
                    result = await self._continue_full_build(g, build_id)
                    report["groups"].setdefault(g, {})["full_build"] = result
                except Exception as e:
                    logger.error(f"Community build failed for {g}: {e}", exc_info=True)
                    report["groups"].setdefault(g, {})["full_build_error"] = str(e)[:300]
            report["llm_calls"] = self._budget.used
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.last_run = {**report, "status": "done"}
            logger.info(f"Community maintenance: {report}")
            return report

    async def full_build(self, group_id: str) -> int:
        """Manual rebuild of one group, unlimited budget. Returns community count."""
        async with self._lock:
            self._budget = LLMBudget(None)
            build_id = await self._start_full_build(group_id)
            await self._continue_full_build(group_id, build_id)
            records = await self._q(
                "MATCH (c:Community {group_id: $g}) RETURN count(c) AS n", g=group_id
            )
            return int(records[0]["n"]) if records else 0

    async def status(self, group_id: str) -> Dict[str, Any]:
        state = await self._state(group_id)
        drafts = await self._q(
            """
            MATCH (d:CommunityDraft {group_id: $g})
            RETURN count(d) AS total, count(CASE WHEN d.done THEN 1 END) AS done
            """,
            g=group_id,
        )
        d = drafts[0] if drafts else {"total": 0, "done": 0}
        built = self._as_datetime(state.get("full_built_at"))
        return {
            "full_built_at": built.isoformat() if built else None,
            "build_in_progress": bool(state.get("build_id")),
            "drafts_done": int(d["done"]),
            "drafts_total": int(d["total"]),
            "last_run": self.last_run or None,
        }
