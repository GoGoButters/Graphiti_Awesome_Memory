"""
Apply a parent profile's current routing to its history: move the episodes
that belong to child memories out of the parent memory.

  python -m app.tools.migrate_routes classify --group G --out /backups/routes.jsonl [--concurrency 4]
  python -m app.tools.migrate_routes apply    --report /backups/routes.jsonl [--limit N] [--dry-run]

classify (read-only): runs the write router over every episode of G and writes
one decision per episode. Review the report before applying.
apply: oldest first, for each episode with a part routed to a child:
  1. every child part is ingested into the child memory with the episode's
     original time (reference_time), marked routed_from = G;
  2. the part that stays (if the episode was split) is re-ingested into G with
     the original time;
  3. only then the original episode is removed from G. Facts supported by other
     episodes stay (the episode is only unlinked from them).
Progress is appended to <report>.done, so an interrupted run resumes.
Model settings come from the instance settings stored in Neo4j.
"""
import argparse
import asyncio
import json
import logging
import os
import sys
from typing import Any, Dict, List

logger = logging.getLogger("migrate")

REMOVE_EPISODE = """
MATCH (e:Episodic {uuid: $uuid})
OPTIONAL MATCH ()-[r:RELATES_TO]->() WHERE r.uuid IN coalesce(e.entity_edges, [])
WITH e, collect(r) AS rs
WITH e, [r IN rs WHERE size(coalesce(r.episodes, [])) <= 1] AS only_here,
        [r IN rs WHERE size(coalesce(r.episodes, [])) > 1] AS shared
FOREACH (x IN shared | SET x.episodes = [y IN x.episodes WHERE y <> e.uuid])
FOREACH (x IN only_here | DELETE x)
WITH e
OPTIONAL MATCH (e)-[:MENTIONS]->(n:Entity)
WITH e, collect(n) AS ns
DETACH DELETE e
WITH ns UNWIND ns AS n
WITH n WHERE NOT EXISTS { (:Episodic)-[:MENTIONS]->(n) }
DETACH DELETE n
RETURN count(n) AS orphans
"""


def _iso(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "to_native"):
        v = v.to_native()
    return v.isoformat()


async def _setup():
    from app.services import settings_service

    await settings_service.load()


async def classify(args) -> None:
    from app.services import router
    from app.services.graphiti_client import graphiti_client
    from app.services.platform import store

    await _setup()
    parent = await store.get_by_group(args.group)
    if not parent or parent.get("parent_id"):
        sys.exit(f"{args.group} is not a top-level profile")
    children = await store.children(parent["id"])
    if not children:
        sys.exit("the profile has no children")
    res = await graphiti_client._driver.execute_query(
        """
        MATCH (e:Episodic {group_id: $g})
        RETURN e.uuid AS uuid, e.content AS content, e.created_at AS created_at,
               e.source_description AS source
        ORDER BY e.created_at
        """,
        g=args.group,
    )
    episodes = [dict(r) for r in res.records][: args.limit or None]
    print(f"{len(episodes)} episodes, children: {[c['name'] for c in children]}", file=sys.stderr)
    sem = asyncio.Semaphore(args.concurrency)
    results: Dict[str, Dict[str, Any]] = {}

    async def one(ep):
        async with sem:
            decision = await router.route(parent, children, ep["content"] or "")
        results[ep["uuid"]] = {
            "uuid": ep["uuid"], "created_at": _iso(ep["created_at"]), "source": ep["source"],
            "content": ep["content"], "parts": decision["parts"], "fallback": decision.get("fallback"),
        }

    await asyncio.gather(*(one(e) for e in episodes))
    counts = {"stay": 0, "move": 0, "split": 0, "fallback": 0}
    with open(args.out, "w", encoding="utf-8") as out:
        for ep in episodes:
            r = results[ep["uuid"]]
            groups = {p["group_id"] for p in r["parts"]}
            kind = "stay" if groups == {args.group} else ("move" if args.group not in groups else "split")
            r["kind"] = kind
            counts[kind] += 1
            counts["fallback"] += bool(r["fallback"])
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps(counts), file=sys.stderr)


async def apply(args) -> None:
    from app.services.graphiti_client import graphiti_client
    from app.services.platform import store

    await _setup()
    rows = [json.loads(l) for l in open(args.report, encoding="utf-8") if l.strip()]
    rows = [r for r in rows if r["kind"] in ("move", "split")]
    done_path = args.report + ".done"
    done = set(open(done_path).read().split()) if os.path.exists(done_path) else set()
    todo = [r for r in rows if r["uuid"] not in done][: args.limit or None]
    print(f"{len(rows)} episodes to move, {len(done)} done, {len(todo)} in this run", file=sys.stderr)
    if args.dry_run:
        return
    group = None
    for i, r in enumerate(todo, 1):
        exists = await graphiti_client._driver.execute_query(
            "MATCH (e:Episodic {uuid: $u}) RETURN e.group_id AS g", u=r["uuid"])
        if not exists.records:
            print(f"[{i}/{len(todo)}] {r['uuid']} already gone, skipped", file=sys.stderr)
            with open(done_path, "a") as f:
                f.write(r["uuid"] + "\n")
            continue
        group = exists.records[0]["g"]
        owner = await store.get_by_group(group)
        source = (r.get("source") or "").replace(" (user)", "").replace(" (assistant)", "") or "migration"
        ok = True
        for part in r["parts"]:
            meta = {"source": source, "reference_time": r["created_at"], "router_class": part["memory"],
                    "written_by": owner["id"] if owner else None, "agent": owner["name"] if owner else None,
                    "migrated_from": r["uuid"]}
            if part["group_id"] != group:
                meta["routed_from"] = group
            already = await graphiti_client._driver.execute_query(
                "MATCH (e:Episodic {group_id: $g, migrated_from: $m}) WHERE e.content = $t RETURN count(e) AS n",
                g=part["group_id"], m=r["uuid"], t=part["text"],
            )
            if already.records and already.records[0]["n"]:
                continue  # ingested by an interrupted run
            for attempt in range(3):
                try:
                    await graphiti_client.add_episode(part["group_id"], part["text"], meta)
                    break
                except Exception as e:
                    logger.warning(f"{r['uuid']} → {part['group_id']} attempt {attempt + 1}: {e}")
                    await asyncio.sleep(10 * (attempt + 1))
            else:
                ok = False
                break
        if not ok:
            print(f"[{i}/{len(todo)}] {r['uuid']} FAILED, original kept", file=sys.stderr)
            continue
        await graphiti_client._driver.execute_query(REMOVE_EPISODE, uuid=r["uuid"])
        with open(done_path, "a") as f:
            f.write(r["uuid"] + "\n")
        print(f"[{i}/{len(todo)}] {r['created_at'][:10]} {r['kind']} → "
              f"{', '.join(p['memory'] for p in r['parts'])}", file=sys.stderr)


def main():
    logging.basicConfig(level=logging.WARNING)
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("classify")
    c.add_argument("--group", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--concurrency", type=int, default=4)
    c.add_argument("--limit", type=int, default=0, help="first N episodes only (trial runs)")
    a = sub.add_parser("apply")
    a.add_argument("--report", required=True)
    a.add_argument("--limit", type=int, default=0)
    a.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    asyncio.run({"classify": classify, "apply": apply}[args.cmd](args))


if __name__ == "__main__":
    main()
