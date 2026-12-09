#!/usr/bin/env python3
"""
Retrieval quality eval for graphiti-memory.

Runs the real recall pipeline (app.services.memory_service.search) for a profile
exactly as an MCP client would, and scores the ranked facts against a gold set.

Run it inside the app container so it uses the deployed code and settings:

    docker compose exec -T graphiti python /app/scripts/memory_eval.py --profile Hermes

Gold file format (JSON Lines), one case per line:

    {"id": "F10", "category": "factual", "query": "текущая версия панели Remnawave",
     "must_all": ["3.4.7"], "must_none": [], "expect_empty": false,
     "note": "version only lives in the community summary"}

* `must_all`   — every string must appear in one fact (or its source snippet)
                 for that fact to count as the answer.
* `must_none`  — a fact containing any of these never counts.
* `expect_empty` — negative case: the memory has no answer. Scored as abstention
                 (empty fact list, or every score below --abstain-threshold).

Metrics: hit@1/3/8, MRR, precision@8, abstention@negative, latency p50/p90/p95,
answer size in characters and approximate tokens.
"""
import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # /app when run inside the container
DEFAULT_GOLD = os.path.join(HERE, "eval_gold.jsonl")


def _norm(text: str) -> str:
    text = (text or "").lower()
    for a, b in (("\u00a0", " "), ("ё", "е"), ("\u2011", "-"), ("\u2013", "-"), ("\u2014", "-")):
        text = text.replace(a, b)
    text = " ".join(text.split())
    # "4 800" and "4 800 €" must match "4800"; versions/IPs are unaffected
    return re.sub(r"(?<=\d) (?=\d)", "", text)


def _flatten_answer(text: str) -> str:
    """The proxy sometimes wraps the answer in JSON; concatenate its string values."""
    stripped = text.strip()
    if not stripped.startswith(("{", "[")):
        return text
    try:
        data = json.loads(stripped)
    except Exception:
        return text
    parts: List[str] = []

    def walk(node) -> None:
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return " ".join(parts) or text


def _candidate_texts(hit: Dict[str, Any]) -> str:
    parts = [hit.get("fact") or ""]
    if hit.get("source"):
        parts.append(hit["source"])
    return _norm(" ".join(parts))


def _case_rank(case: Dict[str, Any], facts: List[Dict[str, Any]]) -> Optional[int]:
    """1-based rank of the first fact that answers the case."""
    must_all = [_norm(s) for s in case.get("must_all") or []]
    must_none = [_norm(s) for s in case.get("must_none") or []]
    for i, hit in enumerate(facts, 1):
        text = _candidate_texts(hit)
        if any(s in text for s in must_none):
            continue
        if all(s in text for s in must_all):
            return i
    return None


def _pct(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


async def _apply_stored_settings() -> None:
    """Use the same settings the server applies from the store (UI), not code defaults."""
    from app.services import settings_service

    await settings_service.load()


async def _make_ctx(profile: str):
    from app.core.auth import ProfileContext
    from app.services.platform import store

    profiles = await store.list_profiles()
    wanted = (profile or "").strip().lower()
    match = None
    for p in profiles:
        if (p.get("name") or "").lower() == wanted or p["group_id"] == profile or p["id"] == profile:
            match = p
    if not match:
        names = ", ".join(p.get("name") or p["group_id"] for p in profiles)
        sys.exit(f"no profile «{profile}»; available: {names}")
    children = await store.children(match["id"])
    return ProfileContext(profile=match, children=children)


_READ_PROMPT = """Answer the question using only the records below.

Question: {query}

Records:
{context}

If the records do not contain the answer, reply exactly NO_DATA.
Otherwise answer in one short sentence with the exact values from the records.
Plain text, no JSON."""


async def _read_answer(client, model: str, query: str, facts, episodes) -> Dict[str, Any]:
    """Let a model answer from the returned context, as a client would."""
    context = "\n".join(f"- {f['fact']}" for f in facts[:8])
    context += "\n" + "\n".join(f"- {e['text'][:400]}" for e in episodes[:4])
    try:
        resp = await asyncio.wait_for(
            client.chat.completions.create(
                model=model,
                messages=[{"role": "user",
                           "content": _READ_PROMPT.format(query=query, context=context)}],
                max_tokens=200,
                temperature=0,
            ),
            timeout=40.0,
        )
        text = (resp.choices[0].message.content or "").strip()
    except Exception as e:
        return {"answer": f"ERROR {type(e).__name__}", "ok": False}
    lowered = text.lower()
    return {"answer": text[:800], "no_data": "no_data" in lowered or "no data" in lowered}


async def run(args) -> Dict[str, Any]:
    from app.core.config import settings
    from app.services import memory_service as ms

    cases: List[Dict[str, Any]] = []
    with open(args.gold, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    if args.only:
        wanted = {s.strip() for s in args.only.split(",")}
        cases = [c for c in cases if c["id"] in wanted]
    if args.categories:
        wanted = {s.strip() for s in args.categories.split(",")}
        cases = [c for c in cases if c.get("category") in wanted]

    await _apply_stored_settings()
    llm = None
    if args.reader:
        from app.services.graphiti_client import graphiti_client

        llm = graphiti_client
    ctx = await _make_ctx(args.profile)
    print(f"profile: {ctx.profile.get('name')} · memories: {', '.join(p.get('name') or p['group_id'] for p in ctx.profiles)}")
    print(f"gold: {args.gold} · cases: {len(cases)} · limit: {args.limit}\n")

    rows = []
    thresholds = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]
    for case in cases:
        started = time.perf_counter()
        error = None
        try:
            res = await asyncio.wait_for(
                ms.search(ctx, case["query"], limit=args.limit), timeout=args.timeout
            )
            raw_facts = res.get("facts") or []
            raw_episodes = res.get("episodes") or []
            topics = res.get("topics") or []
            no_data = bool(res.get("no_data"))
            pool = [{"fact": f.get("fact") or "", "score": f.get("score") or 0.0,
                     "memory": f.get("memory")} for f in raw_facts]
            pool += [{"fact": e.get("text") or "", "score": e.get("score") or 0.0,
                      "memory": e.get("memory")} for e in raw_episodes]
            pool.sort(key=lambda h: -(float(h["score"]) if h["score"] is not None else 0.0))
            facts = pool
        except Exception as e:  # keep going: one failed query must not kill the run
            error = f"{type(e).__name__}: {e}"
            facts, topics, no_data, raw_facts, raw_episodes = [], [], False, [], []
        elapsed = time.perf_counter() - started
        rank = _case_rank(case, facts) if not case.get("expect_empty") else None
        relevant = 0
        if not case.get("expect_empty"):
            must_all = [_norm(s) for s in case.get("must_all") or []]
            must_none = [_norm(s) for s in case.get("must_none") or []]
            for hit in facts[:8]:
                text = _candidate_texts(hit)
                if not any(s in text for s in must_none) and all(s in text for s in must_all):
                    relevant += 1
        topic_hit = False
        if not case.get("expect_empty"):
            must_all = [_norm(s) for s in case.get("must_all") or []]
            for t in topics:
                text = _norm(f"{t.get('name') or ''} {t.get('summary') or ''}")
                if all(s in text for s in must_all):
                    topic_hit = True
                    break
        scores = [float(f.get("score") or 0.0) for f in facts]
        read = None
        if args.reader and error is None:
            read = await _read_answer(llm.llm_http, settings.LLM_MODEL, case["query"],
                                      raw_facts, raw_episodes)
            read["answer_text"] = _flatten_answer(read.get("answer") or "")
            if case.get("expect_empty"):
                read["ok"] = bool(read.get("no_data"))
            else:
                answer = _norm(read.get("answer_text") or "")
                read["ok"] = all(_norm(x) in answer for x in case.get("must_all") or [])
        rows.append({
            "id": case["id"],
            "category": case.get("category"),
            "query": case["query"],
            "expect_empty": bool(case.get("expect_empty")),
            "rank": rank,
            "relevant_at_8": relevant,
            "answer_in_topics": topic_hit,
            "latency_s": round(elapsed, 3),
            "facts": len(facts),
            "graph_facts": len(raw_facts),
            "raw_episodes": len(raw_episodes),
            "no_data": no_data,
            "topics": len(topics),
            "top_score": round(max(scores), 4) if scores else None,
            "scores": [round(s, 4) for s in scores],
            "chars": sum(len(f.get("fact") or "") for f in facts),
            "answer": [{"rank": i, "score": f.get("score"), "fact": (f.get("fact") or "")[:400],
                        "memory": f.get("memory")} for i, f in enumerate(facts, 1)],
            "error": error,
            "reader": read,
        })
        mark = "·" if case.get("expect_empty") else ("✓" if rank else "✗")
        print(f"{mark} {case['id']:<4} {elapsed:5.2f}s rank={rank or '-':<2} {case['query'][:70]}")

    summary = _summarize(rows, thresholds, args.abstain_threshold)
    if args.reader:
        scored = [r for r in rows if r.get("reader") and not r["error"]]
        summary["reader"] = {
            "n": len(scored),
            "accuracy_pct": round(sum(1 for r in scored if r["reader"].get("ok")) / (len(scored) or 1) * 100, 1),
            "per_category": {},
        }
        for cat in sorted({r["category"] for r in scored}):
            items = [r for r in scored if r["category"] == cat]
            summary["reader"]["per_category"][cat] = round(
                sum(1 for r in items if r["reader"].get("ok")) / (len(items) or 1) * 100, 1)
    return {"run": {"at": datetime.now().isoformat(timespec="seconds"), "profile": ctx.profile.get("name"),
                    "limit": args.limit, "gold": os.path.basename(args.gold)},
            "summary": summary, "rows": rows}


def _summarize(rows: List[Dict[str, Any]], thresholds: List[float], abstain_threshold: float) -> Dict[str, Any]:
    positives = [r for r in rows if not r["expect_empty"] and not r["error"]]
    negatives = [r for r in rows if r["expect_empty"] and not r["error"]]

    def block(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        n = len(items) or 1
        lat = [r["latency_s"] for r in items]
        shown = sum(min(r["facts"], 8) for r in items)
        relevant = sum(r.get("relevant_at_8", 0) for r in items)
        return {
            "n": len(items),
            "hit@1": round(sum(1 for r in items if r["rank"] == 1) / n * 100, 1),
            "hit@3": round(sum(1 for r in items if r["rank"] and r["rank"] <= 3) / n * 100, 1),
            "hit@8": round(sum(1 for r in items if r["rank"] and r["rank"] <= 8) / n * 100, 1),
            "mrr": round(sum(1 / r["rank"] for r in items if r["rank"]) / n, 3),
            "precision@8": round(relevant / shown, 3) if shown else 0.0,
            "answer_in_topics": sum(1 for r in items if r.get("answer_in_topics")),
            "p50_s": round(_pct(lat, 0.5), 2),
            "p95_s": round(_pct(lat, 0.95), 2),
            "avg_chars": round(statistics.mean([r["chars"] for r in items]) / 4) if items else 0,
        }

    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_cat.setdefault(r["category"] or "-", []).append(r)

    abstained = sum(1 for r in negatives
                    if r["facts"] == 0 or (r["top_score"] is not None and r["top_score"] < abstain_threshold))
    false_abstain = sum(1 for r in positives
                        if r["top_score"] is None or r["top_score"] < abstain_threshold)

    # Offline threshold sweep: what abstention / recall trade-off each cut gives
    sweep = []
    for t in thresholds:
        neg_ok = sum(1 for r in negatives
                     if r["facts"] == 0 or (r["top_score"] is not None and r["top_score"] < t))
        pos_dropped = sum(1 for r in positives
                          if r["top_score"] is None or r["top_score"] < t)
        sweep.append({
            "threshold": t,
            "abstention_pct": round(neg_ok / (len(negatives) or 1) * 100, 1),
            "positives_dropped_pct": round(pos_dropped / (len(positives) or 1) * 100, 1),
        })

    return {
        "all": block(positives),
        "by_category": {k: block(v) for k, v in sorted(by_cat.items())},
        "negatives": {"n": len(negatives), "abstained": abstained,
                      "abstention_pct": round(abstained / (len(negatives) or 1) * 100, 1),
                      "threshold": abstain_threshold},
        "positives_without_signal": false_abstain,
        "threshold_sweep": sweep,
    }


def _print_summary(summary: Dict[str, Any]) -> None:
    def line(label: str, b: Dict[str, Any]) -> str:
        return (f"{label:<14} n={b['n']:<3} hit@1={b['hit@1']:>5}% hit@3={b['hit@3']:>5}% "
                f"hit@8={b['hit@8']:>5}% MRR={b['mrr']:<5} p50={b['p50_s']}s p95={b['p95_s']}s "
                f"~{b['avg_chars']} tok")

    print("\n" + line("ALL", summary["all"]))
    for cat, b in summary["by_category"].items():
        print(line(cat, b))
    neg = summary["negatives"]
    print(f"\nabstention: {neg['abstained']}/{neg['n']} = {neg['abstention_pct']}% "
          f"(threshold {neg['threshold']})")
    print("threshold sweep (abstention vs positives dropped):")
    for s in summary["threshold_sweep"]:
        print(f"  {s['threshold']:<4} abstain={s['abstention_pct']:>5}%  "
              f"positives_dropped={s['positives_dropped_pct']:>5}%")
    reader = summary.get("reader")
    if reader:
        print(f"\nreader accuracy: {reader['accuracy_pct']}% over {reader['n']} cases")
        for cat, acc in reader["per_category"].items():
            print(f"  {cat:<14} {acc}%")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--profile", default="Hermes", help="profile name/group to evaluate")
    p.add_argument("--gold", default=DEFAULT_GOLD)
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--abstain-threshold", type=float, default=0.0,
                   help="a negative counts as abstained when empty or top score below this")
    p.add_argument("--only", default="", help="comma-separated case ids")
    p.add_argument("--categories", default="")
    p.add_argument("--out", default="", help="write the full JSON report here")
    p.add_argument("--compare", default="", help="baseline JSON: print metric deltas")
    p.add_argument("--reader", action="store_true", help="also answer each case from the context and score it")
    args = p.parse_args()

    report = asyncio.run(run(args))
    _print_summary(report["summary"])

    if args.compare and os.path.exists(args.compare):
        with open(args.compare, encoding="utf-8") as f:
            base = json.load(f)["summary"]
        a, b = base["all"], report["summary"]["all"]
        print(f"\nvs {os.path.basename(args.compare)}: "
              f"hit@8 {a['hit@8']}% -> {b['hit@8']}% ({b['hit@8'] - a['hit@8']:+.1f}) · "
              f"hit@3 {a['hit@3']}% -> {b['hit@3']}% ({b['hit@3'] - a['hit@3']:+.1f}) · "
              f"MRR {a['mrr']} -> {b['mrr']} ({b['mrr'] - a['mrr']:+.3f}) · "
              f"p95 {a['p95_s']}s -> {b['p95_s']}s")

    out = args.out or os.path.join("/tmp/opencode", f"memory_eval-{datetime.now():%Y%m%d-%H%M%S}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nreport: {out}")

    failed = [r for r in report["rows"] if r["error"]]
    if failed:
        print(f"\n{len(failed)} queries errored, e.g. {failed[0]['id']}: {failed[0]['error']}")


if __name__ == "__main__":
    main()
