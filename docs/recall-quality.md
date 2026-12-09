# Recall quality: what it was, what it is now

2026-12-09. The work below was driven by an external review of this memory (Hermes benchmark,
2026-12-09), by independent measurements of Graphiti/Zep (arXiv 2601.07978 LoCoMo, Hamza Shabbir's
120 probes, ZBS Empathic Bench v3) and by our own gold set.

## The problem

Independent tests agreed on the cause of Graphiti's low scores: **retrieval incompleteness**, not
reasoning. In our deployment it looked like this:

| Symptom | Cause |
|---|---|
| IPs, versions, prices and flag names (`stop_xtr`) not found | recall searched only graph edges; the episode text with the value was never queried |
| Topic summaries crowding out exact answers | communities were always rendered first |
| Repeated facts in the top results | no dedupe across results |
| "Weather tomorrow" returned unrelated facts | no relevance floor, no abstention |
| Exact-token queries near-missed | Neo4j's fulltext analyzer has no Russian morphology, and `4 800` ≠ `4800` |

## What recall does now

1. **Graph facts** — graphiti's combined hybrid search (BM25 + vector + BFS over entities, edges,
   communities), temporal filter and recency weight, as before.
2. **Raw records** — `Episodic.search_text`, a normalized copy of every record (lowercase, `ё→е`,
   digit groups joined so `4 800 → 4800`, each Cyrillic word plus its 4-letter stem so
   `тестового/тестовый` match). Searched by:
   - fulltext BM25 (`episode_search_text` index),
   - exact identifier passes (IPs, versions, snake_case tokens),
   - a value-type pass: when the question asks for an IP / version / price / date, records that
     actually carry such a value are pulled in,
   - fallback to the raw `episode_content` index on a fresh instance.
3. **Fusion** — one cross-encoder pass over facts and records together, a small boost when the
   record carries the requested value type, dedupe of near-identical entries. Scores are therefore
   comparable across kinds and usable for a threshold.
4. **Abstention** — `SEARCH_MIN_SCORE` (0.2) cuts unrelated results; queries for secrets
   (passwords, keys) are refused outright; below the confidence band the model is asked whether the
   records state the answer, and if not the answer is marked `no_direct_answer` instead of being
   presented as fact.
5. **Output** — one ranked list: facts, records and topics by score, with kind, date and memory;
   credentials masked; a line is marked "probably outdated" when a newer line in the same answer
   says the same thing was moved or replaced.
6. **Language** — `MEMORY_LANGUAGE` (`auto` = the language of the records) is passed to the
   topic prompts, so summaries and names are written in the memory's language. A topic name is a
   short noun phrase; English titles and meta-titles ("The summary…") are rejected and retried,
   then fall back to the top member's name.

`history=true` keeps the previous behaviour (no fusion, no floor, no gate) so temporal questions
still see outdated facts with their validity period and source.

## Measurement

`scripts/memory_eval.py` runs the real pipeline for a profile against `scripts/eval_gold.jsonl`
(43 questions: 18 factual, 6 multi-hop, 5 temporal, 6 cross-agent, 8 negative). The first 30 are
the questions from the Hermes benchmark; the rest were added from recent technical records.

Same memory, same questions, legacy pipeline vs now (two runs each, identical within noise):

| Metric | Before (edge-only, no thresholds) | After | Change |
|---|---|---|---|
| hit@1 | 60.0 % | **82.9 %** | +22.9 pp |
| hit@3 | 71.4 % | **91.4 %** | +20.0 pp |
| hit@8 | 77.1 % | **94.3 %** | +17.2 pp |
| MRR | 0.669 | **0.868** | +0.20 |
| Abstention on negatives | 5/8 | **8/8** | +37.5 pp |
| Latency p50 / p95 | 2.7 s / 4.4 s | 3.2–4.3 s / 6.8–7.3 s | +1 s / +2.5 s |
| Answer size | ~143 tok | ~310 tok | +167 tok |

By category after the change: factual 94.4 % hit@8, multi-hop 100 %, temporal 80 %, cross-agent
100 %, negatives 8/8 abstained.

The two remaining retrieval misses are known: `F9` — the record with the test-stand IP exists and is
pulled in by the value pass, but the reranker still puts broader "white list" records above it;
`T4` — the `Sync/Shadow` removal is described in a summary, not in a fact or a record that matches
the Russian wording of the question.

## Answer shape and latency

The answer is a single list ordered by the fusion score, so a raw record that outranks a fact is
printed above it (this is what the MCP client sees and what MRR measures). Topics no longer sit
above everything: they compete on the same score and respect the relevance floor.

## Reranker

The fusion reranker is what makes scores comparable and drives abstention. When the endpoint is
unavailable (it answers 402 when its account balance is empty), recall degrades twice: first to
embedding cosine similarity, then to reciprocal-rank fusion, and reports `degraded` in the
response.

Measured on the same 43 questions, 2026-12-09:

| Path | hit@8 | abstention | p50 / p95 |
|---|---|---|---|
| Cross-encoder (working balance) | **94.3 %** | **8/8** | 3.2–4.3 s / 6.8–7.3 s |
| Embedding fallback (Jina balance empty) | 82.9 % | 2/8 | 5.7 s / 18.3 s |

The fallback keeps answers coming but weakens abstention: without a cross-encoder neither cosine
nor RRF separates "related" from "answers the question". Restoring the reranker account (or
pointing `RERANKER_BASE_URL`/`RERANKER_MODEL` at another `/rerank` endpoint) brings the first row
back; no code change is needed.

## Latency

The floor is the remote embedding call (~1.4 s, sometimes much more when cold) inside graphiti's
graph search; the record search itself costs ~0.02 s and the fusion rerank ~0.5 s. A local
embedding model would cut the dominant part. The embedding cache wrapper was tried and reverted:
graphiti validates the embedder type and rejects a subclass that does not pass through its
`OpenAIEmbedder` config.

## Topics language

`MEMORY_LANGUAGE` (`auto` by default) is resolved per memory from its records and passed to the
topic prompts. Measured after the rebuild: 92 % of topic summaries are Russian (was 46 %), none
carry English meta-titles ("The summary…"). Names come from the community's central entity, so
product and host names stay Latin. `python -m app.tools.rebuild_communities [--no-llm]` rebuilds
topics for all memories (with `--backup` first); `--no-llm` builds names and summaries from the
members themselves, which is what the flaky free model needed.

## Knobs (UI → Settings → Search)

| Key | Default | Meaning |
|---|---|---|
| `SEARCH_EPISODES_ENABLED` | true | search raw records next to facts |
| `SEARCH_EPISODES_LIMIT` | 12 | record candidates before fusion |
| `SEARCH_EPISODES_MAX_SHOWN` | 4 | raw records returned |
| `SEARCH_MIN_SCORE` | 0.2 | relevance floor (cross-encoder score) |
| `SEARCH_ANSWER_GATE` | true | model check whether the records answer the question |
| `SEARCH_GATE_BELOW_SCORE` | 0.45 | run the check below this top score |
| `USE_RERANKER` | true | graphiti's own edge reranker (fusion rerank is always on) |

## Reproducing

```bash
make eval                     # 43 gold questions on the «Hermes» profile
make eval-quick               # factual + negative only
docker compose exec graphiti python /app/scripts/memory_eval.py --profile Hermes \
    --reader --compare /backups/eval.json
```

`--reader` additionally lets the model answer from the returned context and scores that answer;
`--compare` prints deltas against an earlier JSON report.

## Not done yet

- **LoCoMo / LongMemEval** in the same harness as arXiv 2601.07978. The dataset and adapter plan
  exist, but ingesting 10 long conversations costs hours of extraction and LLM tokens; run it in a
  separate profile when a comparison with published numbers is needed.
- **Re-extraction of old records** with the new "keep exact values" instruction. Not needed for
  recall (the records are searched directly), only for fact-level precision.
- **Local embedder** to bring p95 under 4 s.
