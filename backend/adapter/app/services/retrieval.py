"""
Raw-episode retrieval and score fusion for recall.

Facts (graph edges) are a lossy view of what was written: exact IPs, versions,
prices and identifiers live in the episode text, and graph extraction does not
always lift them into a fact. This module searches the episodes themselves and
fuses them with the fact hits, so one query returns both.

Everything is ranked by the same cross-encoder, which makes the scores
comparable across kinds and usable for an abstention threshold.
"""
import asyncio
import logging
import re
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

INDEX_NAME = "episode_search_text"

_LUCENE_SPECIALS = re.compile(r'([+\-!(){}\[\]^"~*?:\\/])')
_DIGIT_GAP = re.compile(r"(?<=\d)[ \u00a0](?=\d)")
_CYRILLIC_WORD = re.compile(r"[а-я]+")


def _stem_cyrillic(match: "re.Match[str]") -> str:
    """Index each Russian word together with its 4-letter stem.

    Neo4j's fulltext analyzers have no Russian morphology, so without this
    "релея" never matches "релей" and "тестового" never matches "тестовый".
    The 4-letter prefix is crude on purpose: it collides rarely enough and the
    cross-encoder settles the order.
    """
    word = match.group(0)
    return word if len(word) < 5 else f"{word} {word[:4]}"


def normalize_for_search(text: str) -> str:
    """Lowercase; join digit groups and fold Cyrillic word forms.

    "4 800 €" and "4800" become the same token; "тестового"/"тестовый" share
    the stem "тест". Identifiers (IPs, versions, snake_case) are left intact.
    """
    text = (text or "").lower()
    for a, b in (("\u00a0", " "), ("ё", "е"), ("\u2011", "-"), ("\u2013", "-"), ("\u2014", "-")):
        text = text.replace(a, b)
    return _CYRILLIC_WORD.sub(_stem_cyrillic, _DIGIT_GAP.sub("", text))


def _query_terms(query: str) -> List[str]:
    normalized = normalize_for_search(query)
    terms = re.findall(r"[0-9a-zа-я_@./:-]{2,}", normalized)
    stop = {"and", "the", "for", "что", "как", "где", "кто", "это", "какой", "какая", "какие",
            "куда", "когда", "чем", "при", "для", "или", "если", "есть", "был", "была", "было"}
    out = []
    for t in terms:
        t = t.strip(".,;:()-/")
        if len(t) >= 2 and t not in stop:
            out.append(t)
    return out


def _lucene_query(terms: List[str]) -> str:
    escaped = [_LUCENE_SPECIALS.sub(r"\\\1", t) for t in terms]
    return " OR ".join(escaped)


def _identifiers(terms: List[str]) -> List[str]:
    """Terms worth an exact substring pass: IPs, versions, glibc names, tokens."""
    out = []
    for t in terms:
        if len(t) < 3:
            continue
        if any(ch.isdigit() for ch in t) or "_" in t or ("." in t and len(t) >= 5):
            out.append(t)
    return out[:6]


def _snippet(content: str, terms: List[str], size: int = 600) -> str:
    """A window of the episode around the first matching term, else its head."""
    if not content:
        return ""
    lowered = content.lower()
    best = -1
    for t in terms:
        i = lowered.find(t.lower())
        if i != -1 and (best == -1 or i < best):
            best = i
    if best <= 0:
        return content[:size]
    start = max(0, best - size // 3)
    return content[start:start + size]


def _dedupe(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Drop facts/episodes that repeat a better-ranked text."""
    kept: List[Dict[str, Any]] = []
    for item in items:
        text = normalize_for_search(item["text"])[:400]
        duplicate = False
        for other in kept:
            other_text = normalize_for_search(other["text"])[:400]
            if text == other_text:
                duplicate = True
                break
            if len(text) > 80 and len(other_text) > 80:
                if text in other_text or other_text in text:
                    duplicate = True
                    break
                if SequenceMatcher(None, text, other_text).ratio() > 0.85:
                    duplicate = True
                    break
        if not duplicate:
            kept.append(item)
    return kept


async def episode_candidates(
    driver,
    groups: List[str],
    query: str,
    limit: int = 10,
    written_by_names: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """Episodes matching the query by full text (BM25) plus exact identifier passes."""
    terms = _query_terms(query)
    if not terms:
        return []
    results: Dict[str, Dict[str, Any]] = {}

    async def _collect(cypher: str, **params) -> None:
        try:
            res = await driver.execute_query(cypher, groups=groups, **params)
        except Exception as e:
            logger.warning(f"Episode search step failed: {type(e).__name__}: {e}")
            return
        for rank, r in enumerate(res.records):
            uuid = r["uuid"]
            if uuid in results:
                results[uuid]["sources"].add(params.get("pass_name", "bm25"))
                continue
            results[uuid] = {
                "uuid": uuid,
                "text": _snippet(r["content"] or "", terms),
                "content": r["content"] or "",
                "group_id": r["g"],
                "created_at": r["t"],
                "written_by": r.get("by"),
                "score": float(r["s"]),
                "rank": rank,
                "sources": {params.get("pass_name", "bm25")},
            }

    await _collect(
        f"""
        CALL db.index.fulltext.queryNodes('{INDEX_NAME}', $q) YIELD node, score
        WHERE node.group_id IN $groups
        RETURN node.uuid AS uuid, node.group_id AS g, node.content AS content,
               node.created_at AS t, node.written_by AS by, score AS s
        ORDER BY score DESC LIMIT $n
        """,
        q=_lucene_query(terms), n=limit * 3, pass_name="bm25",
    )

    for ident in _identifiers(terms):
        await _collect(
            """
            MATCH (e:Episodic)
            WHERE e.group_id IN $groups AND e.search_text CONTAINS $term
            RETURN e.uuid AS uuid, e.group_id AS g, e.content AS content,
                   e.created_at AS t, e.written_by AS by, 1.0 AS s
            ORDER BY e.created_at DESC LIMIT $n
            """,
            term=ident, n=limit, pass_name="exact",
        )

    if not results:
        # No normalized index yet (fresh instance): fall back to the raw index
        await _collect(
            """
            CALL db.index.fulltext.queryNodes('episode_content', $q) YIELD node, score
            WHERE node.group_id IN $groups
            RETURN node.uuid AS uuid, node.group_id AS g, node.content AS content,
                   node.created_at AS t, node.written_by AS by, score AS s
            ORDER BY score DESC LIMIT $n
            """,
            q=_lucene_query(terms), n=limit * 3, pass_name="raw",
        )

    ranked = sorted(results.values(), key=lambda r: -r["score"])[: limit * 2]
    names = written_by_names or {}
    for r in ranked:
        r["agent"] = names.get(r.get("written_by")) or ""
        r.pop("rank", None)
    return ranked


async def rank_candidates(
    reranker,
    query: str,
    candidates: List[Dict[str, Any]],
    recency_weight: float = 0.0,
    recency_factor: Optional[Callable[[Dict[str, Any]], float]] = None,
) -> List[Dict[str, Any]]:
    """Score every candidate (facts and episodes) with one cross-encoder pass.

    Returns the ranked candidates and whether the cross-encoder was used: without
    it the scores are RRF ranks and must not be compared with a score threshold.
    """
    if not candidates:
        return [], False
    scores: List[float]
    if reranker is not None:
        from app.core.config import settings

        try:
            ranked = await asyncio.wait_for(
                reranker.rank(query, [c["text"] for c in candidates]),
                timeout=settings.RERANKER_TIMEOUT,
            )
            by_text = {text: score for text, score in ranked}
            scores = [by_text.get(c["text"], 0.0) for c in candidates]
        except Exception as e:
            logger.warning(f"Fusion rerank failed ({type(e).__name__}: {e}), using RRF")
            reranker = None
    if reranker is None:
        # Reciprocal rank fusion over the incoming order (already relevance ordered)
        scores = [1.0 / (60 + i + 1) for i in range(len(candidates))]

    for i, c in enumerate(candidates):
        score = float(scores[i])
        if recency_weight > 0 and recency_factor is not None:
            score = (1 - recency_weight) * score + recency_weight * recency_factor(c)
        c["score"] = score
    return sorted(candidates, key=lambda c: -c["score"]), reranker is not None


def dedupe_ranked(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Drop near-identical entries (same fact restated, episode repeating a fact)."""
    return _dedupe(candidates)


async def gather(*coros):
    return await asyncio.gather(*coros, return_exceptions=True)


_GATE_PROMPT = """Answer the question using only the records below.

Question: {query}

Records:
{context}

If one of the records states the fact that was asked for (the exact value, name,
date, cause, decision or instruction), reply with that fact in one short line.
If they are only about the same subject but do not state the requested fact,
reply exactly NO_DATA. Do not use outside knowledge. Plain text, no JSON."""


async def answer_gate(client, model: str, query: str, texts: List[str],
                     timeout: float = 8.0) -> Optional[bool]:
    """Ask a model to answer the query from the records, or say NO_DATA.

    Uses the raw OpenAI-compatible client: graphiti's LLMClient always parses a
    JSON object from the reply, which turns a one-word answer into noise.
    Returns None when the check is unavailable, so callers fall back to scores.
    """
    if client is None or not texts:
        return None
    context = "\n".join(f"- {t[:300]}" for t in texts[:5])
    try:
        response = await asyncio.wait_for(
            client.chat.completions.create(
                model=model,
                messages=[{"role": "user",
                           "content": _GATE_PROMPT.format(query=query, context=context)}],
                max_tokens=120,
                temperature=0,
            ),
            timeout=timeout,
        )
        answer = (response.choices[0].message.content or "").strip()
    except Exception as e:
        logger.warning(f"Answer gate failed: {type(e).__name__}: {e}")
        return None
    lowered = answer.lower()
    if "no_data" in lowered or "no data" in lowered or not answer:
        return False
    return True


