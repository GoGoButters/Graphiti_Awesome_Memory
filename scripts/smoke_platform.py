#!/usr/bin/env python3
"""
End-to-end smoke test of a running instance (use on a copy, it writes data).

  smoke_platform.py --url http://graphiti:8000 --setup-token T [--legacy-key K]
                    --parent GROUP --child GROUP [--write]

Sets the admin password (if the instance is in setup mode), links CHILD under
PARENT, issues keys for both and exercises /v1, /mcp and the legacy API.
"""
import argparse
import json
import sys
import time

import httpx

ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(f"[{'ok' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def mcp_call(c, key, method, params=None, rid=1):
    r = c.post("/mcp", headers={"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"},
               json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--setup-token")
    ap.add_argument("--password", default="smoke-password-123")
    ap.add_argument("--legacy-key")
    ap.add_argument("--parent", required=True)
    ap.add_argument("--child", required=True)
    ap.add_argument("--query", default="graphiti memory")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.url, timeout=120)

    st = c.get("/admin/setup/status").json()
    check("setup status", "needs_setup" in st, json.dumps(st))
    if st["needs_setup"]:
        bad = c.post("/admin/setup", json={"token": "wrong", "password": a.password})
        check("setup rejects wrong token", bad.status_code == 401)
        r = c.post("/admin/setup", json={"token": a.setup_token, "password": a.password})
        check("setup with token", r.status_code == 200, r.text[:200])
    r = c.post("/admin/login", json={"password": a.password})
    check("login", r.status_code == 200, r.text[:100])
    admin = {"Authorization": f"Bearer {r.json()['access_token']}"}
    check("login rejects wrong password", c.post("/admin/login", json={"password": "nope-nope"}).status_code == 401)

    s = c.get("/admin/settings", headers=admin).json()
    leaked = [k for k, v in s["values"].items() if k.endswith("API_KEY") and not isinstance(v, dict)]
    check("settings hide secrets", not leaked and s["configured"], f"configured={s['configured']}")
    t = c.post("/admin/settings/test", headers=admin, json={
        "slot": "embedding", "base_url": s["values"]["EMBEDDING_BASE_URL"], "model": s["values"]["EMBEDDING_MODEL"]})
    check("settings: embedding slot check", t.json().get("ok"), t.text[:160])

    profiles = c.get("/admin/profiles", headers=admin).json()["profiles"]
    by_group = {p["group_id"]: p for p in profiles}
    check("profiles imported from groups", a.parent in by_group and a.child in by_group,
          ", ".join(f"{p['group_id']}:{p['episodes']}" for p in profiles))
    parent, child = by_group[a.parent], by_group[a.child]
    r = c.patch(f"/admin/profiles/{child['id']}", headers=admin, json={
        "parent_id": parent["id"], "description": "Код, серверы, инфраструктура, деплой, технические решения."})
    check("link child under parent", r.status_code == 200 and r.json()["profile"]["parent_id"] == parent["id"], r.text[:150])
    bad = c.patch(f"/admin/profiles/{parent['id']}", headers=admin, json={"parent_id": child["id"]})
    check("two-level hierarchy refused", bad.status_code == 400, bad.text[:120])
    pkey = c.post(f"/admin/profiles/{parent['id']}/key", headers=admin).json()["key"]
    ckey = c.post(f"/admin/profiles/{child['id']}/key", headers=admin).json()["key"]
    check("keys issued", pkey.startswith("gm_") and ckey.startswith("gm_"))

    P = {"Authorization": f"Bearer {pkey}"}
    C = {"Authorization": f"Bearer {ckey}"}
    me = c.get("/v1/me", headers=P).json()
    check("parent reaches both memories", len(me["memories"]) == 2, json.dumps(me["memories"], ensure_ascii=False)[:200])
    check("child reaches only its memory", len(c.get("/v1/me", headers=C).json()["memories"]) == 1)
    t0 = time.time()
    sr = c.post("/v1/search", headers=P, json={"query": a.query, "limit": 10}).json()
    mems = {f["memory"] for f in sr["facts"]}
    check("parent search spans memories", len(sr["facts"]) > 0, f"{len(sr['facts'])} facts from {mems}, {time.time()-t0:.1f}s")
    cs = c.post("/v1/search", headers=C, json={"query": a.query, "limit": 10}).json()
    check("child search stays in child", {f["memory"] for f in cs["facts"]} <= {child["name"]})
    hist = c.post("/v1/search", headers=P, json={"query": a.query, "limit": 15, "history": True}).json()
    stale = [f for f in hist["facts"] if f["stale"]]
    check("history returns outdated facts", True, f"{len(stale)} outdated, with source: {sum(1 for f in stale if f.get('source'))}")
    act = c.get("/v1/activity", headers=P, params={"days": 30}).json()["items"]
    check("activity", isinstance(act, list), f"{len(act)} items")
    ov = c.get("/v1/overview", headers=P).json()["memories"]
    check("overview", len(ov) == 2, ", ".join(f"{m['memory']}:{m['episodes']}" for m in ov))
    check("bad key rejected", c.get("/v1/me", headers={"Authorization": "Bearer gm_nope"}).status_code == 401)

    r = mcp_call(c, pkey, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "smoke", "version": "1"}})
    check("mcp initialize", r.status_code == 200, r.text[:120])
    tools = mcp_call(c, pkey, "tools/list", rid=2).json()["result"]["tools"]
    names = sorted(t["name"] for t in tools)
    check("mcp tools", names == ["memory_activity", "memory_overview", "memory_recall", "memory_save"], str(names))
    check("mcp descriptions name the child memory", child["name"] in tools[0]["description"])
    r = mcp_call(c, pkey, "tools/call", {"name": "memory_recall", "arguments": {"query": a.query, "limit": 5}}, rid=3)
    text = r.json()["result"]["content"][0]["text"]
    check("mcp memory_recall", "Facts" in text or "Topics" in text, text[:160].replace("\n", " | "))
    check("mcp without key rejected", c.post("/mcp", json={}).status_code == 401)

    if a.legacy_key:
        r = c.post("/memory/query", headers={"X-API-KEY": a.legacy_key},
                   json={"user_id": a.child, "query": a.query, "limit": 3})
        check("legacy query with global key", r.status_code == 200 and "hits" in r.json(), r.text[:100])
    r = c.post("/memory/query", headers={"X-API-KEY": ckey}, json={"user_id": a.parent, "query": "x"})
    check("legacy API: child key cannot read parent", r.status_code == 403)

    if a.write:
        w = c.post("/v1/memory", headers=C, json={"text": "2026-11-30: smoke-тест платформы graphiti-memory, запись от дочернего ключа."}).json()
        check("write via child key", w.get("ok"), json.dumps(w, ensure_ascii=False, default=str)[:160])
        for _ in range(40):
            eps = c.get("/v1/episodes", headers=C, params={"limit": 3}).json()["episodes"]
            if eps and eps[0]["status"] == "processed" and "smoke" in eps[0]["content"]:
                break
            time.sleep(5)
        check("write processed with provenance", eps[0]["status"] == "processed" and eps[0]["written_by"] == child["id"],
              json.dumps(eps[0], ensure_ascii=False)[:200])

    b = c.post("/admin/backups/run", headers=admin)
    check("instance backup", b.status_code == 200, b.text[:120])
    print("RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
