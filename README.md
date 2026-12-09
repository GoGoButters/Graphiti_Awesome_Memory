<div align="center">
  <img src="logo.png" alt="Graphiti Logo" width="400"/>

# graphiti-memory

</div>

Self-hosted long-term memory for AI agents, built on [Graphiti](https://github.com/getzep/graphiti)
temporal knowledge graphs. One container serves the web UI, a REST API and an MCP endpoint;
Neo4j stores the graphs.

- **Profiles** — each memory is a profile with its own access key (`gm_…`). The same key works
  for MCP and REST; the key decides which memories a client can reach.
- **Child profiles** — a profile can have child memories (one level). A child's description says
  what belongs there; the parent's key reads all of them in one search, and the parent's writes
  are routed into the matching child by the server. A child's key reaches only the child. Give the
  parent key to your main assistant and child keys to specialised agents (coding, 3D, research…).
- **Temporal facts** — outdated facts are kept with their validity period; agents can ask for
  history ("how was it before", "why did it stop working").
- **Family layer** — entities of one family are linked (`SAME_AS`), so the parent's search follows
  them across memories, and a new fact in one memory outdates a contradicting fact in another for
  the parent's view.
- **Everything configured in the UI** — models (main, edge/dedup, fast, embeddings, reranker),
  extraction, search, maintenance; each model is checked live before it is saved and applied
  without a restart.
- **Backups** — full-fidelity archives (every node, relation, datetime and embedding), nightly
  instance backups with rotation, restore that never deletes.

## Quick start

```bash
git clone https://github.com/GoGoButters/Graphiti_Awesome_Memory.git graphiti-memory
cd graphiti-memory
cp .env.template .env          # set NEO4J_PASSWORD
docker compose up -d --build
docker logs graphiti 2>&1 | grep "SETUP TOKEN"
```

Open `http://<host>:8000`, enter the setup token (valid 15 minutes; an expired one is replaced by a
new one in the log), set the admin password. Then:

1. **Настройки → Модели**: base URL, key and model for each slot, *Проверить*, *Сохранить*.
   Any OpenAI-compatible endpoint works (LiteLLM, OpenRouter, vLLM, Ollama…). The main model must
   support the Responses API; the reranker uses a `/rerank` endpoint (Jina/Cohere/llama.cpp style).
2. **Профили → Новый профиль**: create a memory, copy its key and a ready config snippet for your
   agent (Hermes, opencode, Claude Code, Codex, Cursor, VS Code, Gemini CLI, Windsurf, Claude
   Desktop, curl).
3. **+ Дочерний** on a profile: pick a preset or describe what the child holds; check the routing
   with sample text before creating it.

Only bootstrap values live in `.env` (`NEO4J_PASSWORD`, ports, memory limits). Model settings in an
optional `.env.app` seed the UI store on first start.

Forgot the password: `docker exec -w /app graphiti python -m app.tools.profiles reset-password`,
restart, take the new setup token from the log.

## Connecting agents

### MCP (streamable HTTP)

URL `http://<host>:8000/mcp`, header `Authorization: Bearer gm_…`. Tools:

| Tool | Purpose |
|---|---|
| `memory_recall(query, limit=8, history=false, memory="")` | Topics, facts and raw source records for a query across the key's memories; `history=true` adds outdated facts with their validity period and source |
| `memory_save(text, memory="")` | Save one fact; a parent's write is routed to the matching memory unless `memory` names one |
| `memory_activity(days=3)` | What other agents recently wrote into these memories |
| `memory_overview()` | The key's memories, what each holds, main topics |

Tool descriptions list the key's memories and their descriptions, so the agent knows what is where
without an extra call.

### REST

Same key, `Authorization: Bearer gm_…` (or `X-API-KEY`):

| Endpoint | |
|---|---|
| `GET /v1/me` | Profile and reachable memories |
| `POST /v1/memory` `{text, memory?}` | Save |
| `POST /v1/search` `{query, limit, history, memory?}` | Facts + topics |
| `GET /v1/activity?days=3` | Recent writes by others |
| `GET /v1/overview` | Memories and topics |
| `GET /v1/episodes?memory=&limit=` | Raw records |

OpenAPI docs: `/docs`.

### How recall works

A query goes through two retrievers in parallel and one reranker:

1. **Graph facts** — BM25 + vector over entities, edges and communities (graphiti's combined
   hybrid search), temporally filtered and freshness-weighted.
2. **Raw records** — BM25 and exact-identifier passes over the episode text
   (`Episodic.search_text`, a normalized copy: digit groups joined, Cyrillic words stemmed), so
   IPs, versions, prices and flag names that extraction left in the record are still found.
3. **Fusion** — one cross-encoder pass over facts and records together; near-duplicates are
   dropped, so the returned scores are comparable and ordered.

The answer is one ranked list (`## Results`): `fact`, `record` (the original text, where exact
values live) and `topic` lines in score order, each with its date and memory. A line is marked
`probably outdated` when a newer line in the same answer says the same thing was moved or
replaced. Recall abstains instead of guessing: unrelated results are cut by `SEARCH_MIN_SCORE`,
lookups for secrets (passwords, keys) are refused outright, and the answer says so when the
records are related but do not state the requested fact. When the cross-encoder is unavailable
the order falls back to embedding similarity, then to reciprocal-rank fusion.

Topic summaries and names are written in the memory's language: `MEMORY_LANGUAGE` (`auto` by
default) picks the language most of the records are written in.

Search knobs live in the UI (Settings → Search): search over records on/off and its depth,
the relevance floor, the answer check and its confidence band, recency weight, reranker on/off.

### Legacy API

The pre-profile `/memory/append`, `/memory/query`, `/memory/users/{id}/episodes|profile` (with
`user_id` = group id) still work with the old global `ADAPTER_API_KEY` (set it in `.env.app`) or with a
profile key (then only that key's memories). Writes into a profile with children are routed, and a
query on such a profile searches the whole family. Migrate clients to `/mcp` or `/v1` and remove
`ADAPTER_API_KEY` to turn it off.

## Upgrading from the pre-profile version

The old stack (adapter + worker + Redis + nginx frontend, `config.yml` → `scripts/generate_envs.sh`)
is gone. The new image serves everything on one port.

1. Back up first: `GET /admin/users/{id}/backup` on the old adapter for every user (format 1
   archives restore fine), or `neo4j-admin database dump` with Neo4j stopped.
2. `git pull`, then `docker compose up -d --build`. `worker`, `redis` and `frontend` are removed by
   `--remove-orphans`; the Neo4j volume is kept.
3. `.env` only needs `NEO4J_PASSWORD` (and ports if changed). Copy the model settings from the old
   `.env.adapter` into `.env.app` (drop `NEO4J_*`, `REDIS_URL`, `JWT_SECRET`, `ADMIN_*`,
   `ALLOWED_ORIGINS`); they seed the UI store on first start. Keep `ADAPTER_API_KEY` there while old
   clients still use `/memory/*`.
4. Take the setup token from `docker logs graphiti`, set the admin password, check the models in
   **Настройки**. Existing groups become profiles automatically (names = group ids, no keys).
5. Rename the profiles, add descriptions, link child profiles, issue keys and reconnect agents to
   `/mcp` (or `/v1`). The old `graphiti-code-mcp` container and the stdio `mcp_server/` are no longer
   needed once every client has a key; then remove `ADAPTER_API_KEY`.

## Maintenance tools

Run inside the container (`docker exec -w /app graphiti python -m app.tools.<tool> …`):

| Tool | |
|---|---|
| `profiles list / update / issue-key / reset-password` | Profile admin from the shell |
| `audit_invalidations judge / apply / undo` | Re-judge outdated facts with the main model and reopen the ones still true (reversible) |
| `migrate_routes classify / apply` | Move history of a parent memory into its children by the current routing (review the report first; resumable) |

`scripts/backup_roundtrip.py` exports, restores and compares archives (round-trip check, migration
rehearsal); `scripts/smoke_platform.py` exercises a running instance end to end.

## Backups

**Настройки → Бэкапы**: create, download (one memory or the whole instance), restore. Nightly
instance backups go to `BACKUP_DIR` (`./backups` on the host), newest `BACKUP_KEEP` kept.
Archive format 2: `metadata.json`, `nodes.jsonl`, `rels.jsonl`; datetimes are typed, so a restore is
identical to the source. Restore MERGEs and never deletes; restoring one memory under a new id
rewrites its uuids. Format 1 archives are still restorable (MENTIONS links are rebuilt).

### Communities

Communities are topic clusters of a user's entity graph with an LLM summary
(GraphRAG-style). They are built and maintained automatically, with the **fast
model only** (`LLM_FAST_MODEL`; a dedicated LLM client uses it for both model slots).

- **Full build** — first build, and every `COMMUNITY_FULL_REBUILD_DAYS` if the group
  got new episodes. Label propagation over `RELATES_TO`; clusters below
  `COMMUNITY_MIN_SIZE` merge into the cluster most of their neighbours are in,
  isolated leftovers stay unassigned. Each cluster is summarised map-reduce style
  (≈ one call per member, capped at `COMMUNITY_SUMMARY_MAX_MEMBERS`) plus one call
  for its name. Clusters are staged as `:CommunityDraft` nodes, so a build can span
  several nights under the budget; when all are done they replace the group's
  `Community` nodes in one transaction — search never sees a half-built set.
- **Incremental update** (every night, groups with a finished full build):
  1. unassigned entities join the community most of their neighbours belong to — no LLM;
  2. connected groups of leftover entities (≥ `COMMUNITY_MIN_SIZE`) become new communities;
  3. a community whose members changed since its `summary_at` (new members, or members
     mentioned by newer episodes) folds the changed members into its summary — one call
     per `COMMUNITY_UPDATE_BATCH` members, the name is kept. After more than
     `COMMUNITY_RESUMMARY_GROWTH` growth since the last full summary, summary and name
     are rebuilt from scratch instead;
  4. communities left without members are dropped.
- **Budget** — `COMMUNITY_NIGHTLY_LLM_BUDGET` calls per night across all groups:
  incremental updates first, the rest goes to full builds. Work that does not fit
  is deferred to the next night (the first unit of a run always runs).
- **State** is stored in Neo4j (`:CommunityState {group_id, full_built_at, build_id}`),
  so restarts lose nothing.

How agents see communities: `/memory/query` returns matching topics next to the
facts (MCP `code_recall` / `graphiti_recall_context` print them as a "Topics" block),
and `GET /memory/users/{id}/profile` (MCP `code_topics` / `graphiti_get_profile`)
returns the largest topics as an overview.

**Token cost** (one fast-model call ≈ 0.7–1k input + ~150 output tokens):

| Operation | Calls |
|---|---|
| Full build of a group | ≈ number of entities in clusters (≤ 200 per cluster) + 1 per cluster |
| Nightly incremental update | ≈ 1 per changed community (+ new clusters), typically 10–40 per night |
| Search / profile | 0 (no LLM) |


## Recall quality (eval)

`scripts/memory_eval.py` runs the real recall pipeline for a profile and scores a gold set of
questions with known answers (`scripts/eval_gold.jsonl`, categories: factual, multi-hop, temporal,
cross-agent, negative):

```bash
make eval                      # docker compose exec graphiti python /app/scripts/memory_eval.py --profile Hermes
make eval-quick                # factual + negative only
docker compose exec graphiti python /app/scripts/memory_eval.py --profile Hermes --reader --compare /backups/eval.json
```

It reports hit@1/3/8, MRR, precision@8, abstention on questions that must return nothing, latency
p50/p95 and the answer size in tokens, and writes a JSON report. `--reader` additionally lets the
model answer from the returned context and scores that answer.

## Development

```
backend/adapter/app/   FastAPI app: api/v1 (public, platform_admin, admin, memory), services, tools
frontend/              React + Vite + Tailwind admin UI (built into the image)
scripts/               backup round-trip and smoke tests
Dockerfile             single image: UI + API + MCP
```

Tests: `cd backend/adapter && python -m pytest` (no Neo4j or models needed).

## Security notes

- Neo4j listens on loopback only; reach it over an SSH tunnel.
- Profile keys and the admin password are stored as hashes; model API keys are never sent back to
  the UI. Put the UI behind HTTPS (reverse proxy) when it leaves the LAN.

## Support the Project

If you find this project useful, consider supporting its development with a donation:

- **USDT (ERC20)**: `0xd91e775b3636f2be35d85252d8a17550c0f869a6`
- **Bitcoin**: `3Eaa654UHa7GZnKTpYr5Nt2UG5XoUcKXgx`
- **Ethereum (ERC20)**: `0x4dbf76b16b9de343ff17b88963d114f8155a2df0`
- **Tron (TRX)**: `TT9gPkor4QoR9c12x8HLbvCLeNcS9KDutc`

Your support helps maintain and improve this project. Thank you! 🙏

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=GoGoButters/Graphiti_Awesome_Memory&type=Date)](https://star-history.com/#GoGoButters/Graphiti_Awesome_Memory&Date)
