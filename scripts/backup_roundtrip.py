#!/usr/bin/env python3
"""
Backup round-trip check (and migration rehearsal helper).

Runs inside the adapter image (needs app/ on PYTHONPATH):

  export  --uri U --password P --out A.tar.gz [--groups g1,g2]   read-only, all groups by default
  restore --uri U --password P --archive A.tar.gz [--new-group G] [--indices]
  compare A.tar.gz B.tar.gz                                        record-by-record equality
  types   --uri U --password P                                     temporal / embedding types report

Exit code 1 when compare finds differences.
"""
import argparse
import asyncio
import io
import json
import sys
import tarfile

from neo4j import AsyncGraphDatabase

from app.services.backup_service import BackupService, primary_label, _KEY_PROP


def _driver(args):
    return AsyncGraphDatabase.driver(args.uri, auth=(args.user, args.password))


async def cmd_export(args):
    driver = _driver(args)
    svc = BackupService(driver)
    groups = args.groups.split(",") if args.groups else await svc.list_groups()
    meta = await svc.write_archive(groups, args.out)
    await driver.close()
    print(json.dumps(meta["counts"], ensure_ascii=False))


async def cmd_restore(args):
    driver = _driver(args)
    if args.indices:
        from graphiti_core.driver.neo4j_driver import Neo4jDriver

        gdriver = Neo4jDriver(args.uri, args.user, args.password)
        await gdriver.build_indices_and_constraints()
        await gdriver.close()
    res = await BackupService(driver).restore_backup(path=args.archive, new_user_id=args.new_group)
    await driver.close()
    print(res.model_dump_json())
    if res.status != "success":
        sys.exit(1)


def _load(path):
    nodes, rels = {}, {}
    with tarfile.open(path, "r:gz") as tar:
        for line in io.TextIOWrapper(tar.extractfile("nodes.jsonl"), encoding="utf-8"):
            rec = json.loads(line)
            label = primary_label(rec["labels"])
            key = (label, rec["props"].get(_KEY_PROP[label]))
            nodes[key] = (sorted(rec["labels"]), rec["props"])
        for line in io.TextIOWrapper(tar.extractfile("rels.jsonl"), encoding="utf-8"):
            rec = json.loads(line)
            key = (rec["type"], rec["start"], rec["end"], rec["props"].get("uuid")
                   or json.dumps(rec["props"], sort_keys=True))
            if key in rels:
                key = key + (sum(1 for k in rels if k[:4] == key[:4]),)
            rels[key] = rec["props"]
    return nodes, rels


def cmd_compare(args):
    a_nodes, a_rels = _load(args.a)
    b_nodes, b_rels = _load(args.b)
    problems = []
    for name, a, b in (("nodes", a_nodes, b_nodes), ("rels", a_rels, b_rels)):
        missing = a.keys() - b.keys()
        extra = b.keys() - a.keys()
        changed = [k for k in a.keys() & b.keys() if a[k] != b[k]]
        print(f"{name}: a={len(a)} b={len(b)} missing={len(missing)} extra={len(extra)} changed={len(changed)}")
        for k in list(missing)[:3]:
            problems.append(f"{name} missing {k}")
        for k in changed[:3]:
            av, bv = a[k], b[k]
            if isinstance(av, tuple):
                av, bv = av[1], bv[1]
            diff = sorted(f for f in set(av) | set(bv) if av.get(f) != bv.get(f))
            problems.append(f"{name} changed {k}: fields {diff}")
        if missing or extra or changed:
            problems.append(f"{name} differ")
    for p in problems:
        print(" ", p)
    sys.exit(1 if problems else 0)


async def cmd_types(args):
    driver = _driver(args)
    queries = {
        "episodic_created_at": "MATCH (e:Episodic) RETURN valueType(e.created_at) AS t, count(*) AS n",
        "edge_valid_at": "MATCH ()-[r:RELATES_TO]->() RETURN valueType(r.valid_at) AS t, count(*) AS n",
        "edge_expired_at": "MATCH ()-[r:RELATES_TO]->() RETURN valueType(r.expired_at) AS t, count(*) AS n",
        "fact_embedding": "MATCH ()-[r:RELATES_TO]->() RETURN valueType(r.fact_embedding) AS t, count(*) AS n",
        "name_embedding": "MATCH (n:Entity) RETURN valueType(n.name_embedding) AS t, count(*) AS n",
        "orphan_entities": "MATCH (n:Entity) WHERE NOT EXISTS { (:Episodic)-[:MENTIONS]->(n) } RETURN 'orphans' AS t, count(*) AS n",
    }
    for name, q in queries.items():
        res = await driver.execute_query(q)
        print(name, {r["t"]: r["n"] for r in res.records})
    await driver.close()


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("export", "restore", "types"):
        s = sub.add_parser(name)
        s.add_argument("--uri", required=True)
        s.add_argument("--user", default="neo4j")
        s.add_argument("--password", required=True)
        if name == "export":
            s.add_argument("--out", required=True)
            s.add_argument("--groups")
        if name == "restore":
            s.add_argument("--archive", required=True)
            s.add_argument("--new-group")
            s.add_argument("--indices", action="store_true")
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    args = p.parse_args()
    if args.cmd == "compare":
        cmd_compare(args)
    else:
        asyncio.run({"export": cmd_export, "restore": cmd_restore, "types": cmd_types}[args.cmd](args))


if __name__ == "__main__":
    main()
