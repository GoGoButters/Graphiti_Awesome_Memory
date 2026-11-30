"""
Audit of outdated ("invalidated") facts and revert of the false ones.

Graphiti closes a fact (invalid_at / expired_at) when it decides that a newer
episode contradicts it. A weak model makes that call wrongly often, so true
facts vanish from search. This tool re-judges every closed fact with the main
model and can reopen the ones that are still true.

  python -m app.tools.audit_invalidations judge  --out /backups/audit.jsonl [--groups g1,g2] [--limit N]
  python -m app.tools.audit_invalidations apply  --report /backups/audit.jsonl [--dry-run]
  python -m app.tools.audit_invalidations undo   --report /backups/audit.jsonl

judge: read-only. For each closed fact it finds the episode that closed it (the
newest episode of the same memory created before expired_at) and the facts
that episode produced around the same entities, and asks the model whether the
old fact is superseded. Verdicts: superseded | still_true | unclear.
apply: reopens only still_true facts; the previous values are kept on the
relationship (reverted_invalid_at / reverted_expired_at) so undo can restore them.
Model settings come from the instance settings stored in Neo4j.
"""
import argparse
import asyncio
import json
import logging
import sys
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List

logger = logging.getLogger("audit")

JUDGE = """You check facts in a personal knowledge graph. An OLD fact was marked as no longer true
when a NEW record was added. Decide for each old fact whether the new record really means it
stopped being true.

- superseded: the new record states something that cannot be true at the same time
  (a value changed, a thing was replaced, removed, ended, moved, renamed).
- still_true: the new record only adds details, describes a later event, another aspect, or
  repeats it; or the old fact describes a past event, which stays true forever.
- unclear: not enough information.

NEW record ({new_date}):
{episode}

Facts extracted from the new record:
{new_facts}

OLD facts:
{old_facts}

Write each reason in Russian, one short sentence.
Answer JSON only: {{"verdicts": [{{"id": <number>, "verdict": "superseded|still_true|unclear", "reason": "<short>"}}]}}"""


def _iso(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "to_native"):
        v = v.to_native()
    return v.isoformat()


async def _driver_and_settings():
    from app.core.config import settings
    from app.services import settings_service
    from app.services.graphiti_client import graphiti_client

    await settings_service.load()
    return graphiti_client._driver, settings


async def _closed_facts(driver, groups: List[str], limit: int) -> List[Dict[str, Any]]:
    res = await driver.execute_query(
        """
        MATCH (a:Entity)-[r:RELATES_TO]->(b:Entity)
        WHERE r.group_id IN $groups
          AND (r.invalid_at IS NOT NULL OR (r.expired_at IS NOT NULL AND r.expired_at.year < 9999))
          AND r.reverted_at IS NULL
        RETURN r.uuid AS uuid, r.group_id AS g, r.fact AS fact, r.valid_at AS valid_at,
               r.invalid_at AS invalid_at, r.expired_at AS expired_at, a.uuid AS a, b.uuid AS b,
               a.name AS a_name, b.name AS b_name
        ORDER BY r.expired_at
        LIMIT $limit
        """,
        groups=groups, limit=limit,
    )
    return [dict(r) for r in res.records]


async def _closing_episode(driver, fact: Dict[str, Any]):
    closed = fact["expired_at"] or fact["invalid_at"]
    res = await driver.execute_query(
        """
        MATCH (e:Episodic {group_id: $g})
        WHERE e.created_at <= $closed + duration('PT5S')
        RETURN e.uuid AS uuid, e.content AS content, e.created_at AS created_at, e.entity_edges AS edges
        ORDER BY e.created_at DESC LIMIT 1
        """,
        g=fact["g"], closed=closed,
    )
    return dict(res.records[0]) if res.records else None


async def _new_facts(driver, episode: Dict[str, Any], entity_uuids: List[str]) -> List[str]:
    res = await driver.execute_query(
        """
        MATCH (a:Entity)-[r:RELATES_TO]->(b:Entity)
        WHERE r.uuid IN $edges AND (a.uuid IN $ents OR b.uuid IN $ents)
        RETURN r.fact AS fact LIMIT 12
        """,
        edges=episode.get("edges") or [], ents=entity_uuids,
    )
    facts = [r["fact"] for r in res.records]
    if facts:
        return facts
    res = await driver.execute_query(
        "MATCH ()-[r:RELATES_TO]->() WHERE r.uuid IN $edges RETURN r.fact AS fact LIMIT 12",
        edges=episode.get("edges") or [],
    )
    return [r["fact"] for r in res.records]


async def _ask(settings, prompt: str) -> Dict[str, Any]:
    from openai import AsyncOpenAI

    client = AsyncOpenAI(base_url=settings.LLM_BASE_URL, api_key=settings.LLM_API_KEY, timeout=120, max_retries=2)
    messages = [{"role": "user", "content": prompt}]
    try:
        resp = await client.chat.completions.create(
            model=settings.LLM_MODEL, messages=messages, temperature=0, response_format={"type": "json_object"})
    except Exception:
        resp = await client.chat.completions.create(model=settings.LLM_MODEL, messages=messages, temperature=0)
    raw = resp.choices[0].message.content or ""
    start, end = raw.find("{"), raw.rfind("}")
    return json.JSONDecoder().decode(raw[start:end + 1]) if start >= 0 else {}


async def judge(args) -> None:
    driver, settings = await _driver_and_settings()
    if args.groups:
        groups = args.groups.split(",")
    else:
        res = await driver.execute_query(
            "MATCH ()-[r:RELATES_TO]->() WHERE r.group_id IS NOT NULL RETURN DISTINCT r.group_id AS g")
        groups = [r["g"] for r in res.records]
    facts = await _closed_facts(driver, groups, args.limit)
    print(f"{len(facts)} closed facts in {groups}", file=sys.stderr)

    by_episode: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    episodes: Dict[str, Dict[str, Any]] = {}
    orphans = []
    for f in facts:
        ep = await _closing_episode(driver, f)
        if not ep:
            orphans.append(f)
            continue
        episodes[ep["uuid"]] = ep
        by_episode[ep["uuid"]].append(f)

    sem = asyncio.Semaphore(args.concurrency)
    counts = defaultdict(int)
    out = open(args.out, "w", encoding="utf-8")

    def write(f, ep, verdict, reason):
        counts[verdict] += 1
        out.write(json.dumps({
            "uuid": f["uuid"], "group_id": f["g"], "fact": f["fact"],
            "valid_at": _iso(f["valid_at"]), "invalid_at": _iso(f["invalid_at"]), "expired_at": _iso(f["expired_at"]),
            "episode_uuid": ep["uuid"] if ep else None,
            "episode": ((ep or {}).get("content") or "")[:600],
            "verdict": verdict, "reason": reason,
        }, ensure_ascii=False) + "\n")
        out.flush()

    async def one(ep_uuid: str):
        ep = episodes[ep_uuid]
        old = by_episode[ep_uuid]
        for start in range(0, len(old), 10):
            batch = old[start:start + 10]
            ents = list({x for f in batch for x in (f["a"], f["b"])})
            async with sem:
                new = await _new_facts(driver, ep, ents)
                prompt = JUDGE.format(
                    new_date=_iso(ep["created_at"])[:10],
                    episode=(ep["content"] or "")[:1500],
                    new_facts="\n".join(f"- {x}" for x in new) or "(none)",
                    old_facts="\n".join(
                        f"{i}. {f['fact']} (valid since {_iso(f['valid_at'])[:10] or '?'})" for i, f in enumerate(batch)),
                )
                try:
                    answer = await _ask(settings, prompt)
                    verdicts = {int(v["id"]): v for v in answer.get("verdicts", []) if "id" in v}
                except Exception as e:
                    verdicts = {}
                    logger.warning(f"judge failed for episode {ep_uuid}: {e}")
            for i, f in enumerate(batch):
                v = verdicts.get(i) or {}
                verdict = v.get("verdict") if v.get("verdict") in ("superseded", "still_true", "unclear") else "unclear"
                write(f, ep, verdict, (v.get("reason") or "no verdict")[:300])

    await asyncio.gather(*(one(u) for u in by_episode))
    for f in orphans:
        write(f, None, "unclear", "closing episode not found")
    out.close()
    print(json.dumps(dict(counts)), file=sys.stderr)


def _read(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


async def apply(args) -> None:
    driver, _ = await _driver_and_settings()
    rows = [r for r in _read(args.report) if r["verdict"] == "still_true"]
    print(f"{len(rows)} facts to reopen", file=sys.stderr)
    if args.dry_run:
        return
    res = await driver.execute_query(
        """
        UNWIND $uuids AS u
        MATCH ()-[r:RELATES_TO {uuid: u}]->()
        WHERE r.reverted_at IS NULL
        SET r.reverted_invalid_at = r.invalid_at, r.reverted_expired_at = r.expired_at,
            r.reverted_at = datetime(), r.invalid_at = null, r.expired_at = null
        RETURN count(r) AS n
        """,
        uuids=[r["uuid"] for r in rows],
    )
    print(f"reopened {res.records[0]['n']}", file=sys.stderr)


async def undo(args) -> None:
    driver, _ = await _driver_and_settings()
    res = await driver.execute_query(
        """
        UNWIND $uuids AS u
        MATCH ()-[r:RELATES_TO {uuid: u}]->()
        WHERE r.reverted_at IS NOT NULL
        SET r.invalid_at = r.reverted_invalid_at, r.expired_at = r.reverted_expired_at
        REMOVE r.reverted_invalid_at, r.reverted_expired_at, r.reverted_at
        RETURN count(r) AS n
        """,
        uuids=[r["uuid"] for r in _read(args.report)],
    )
    print(f"restored {res.records[0]['n']}", file=sys.stderr)


def main():
    logging.basicConfig(level=logging.WARNING)
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge")
    j.add_argument("--out", required=True)
    j.add_argument("--groups")
    j.add_argument("--limit", type=int, default=100000)
    j.add_argument("--concurrency", type=int, default=4)
    a = sub.add_parser("apply")
    a.add_argument("--report", required=True)
    a.add_argument("--dry-run", action="store_true")
    u = sub.add_parser("undo")
    u.add_argument("--report", required=True)
    args = p.parse_args()
    asyncio.run({"judge": judge, "apply": apply, "undo": undo}[args.cmd](args))


if __name__ == "__main__":
    main()
