"""
UI-managed settings: stored in Neo4j, overlaid onto ``app.core.config.settings``
and applied without a restart.

* First start: the store is seeded from the environment (so an existing
  deployment keeps its models); afterwards the stored values win.
* Saving checks every changed model slot with a live call first; nothing is
  stored if a check fails. The last configuration that passed is kept as
  ``last_good`` and can be restored.
* Changing the embedding model of a memory that already has vectors needs an
  explicit re-embed (vectors of different models are not comparable).
"""
import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.core.settings_schema import FIELDS, GROUPS, MODEL_SLOTS, managed_keys, secret_keys
from app.services.graphiti_client import RemoteRerankerClient, graphiti_client
from app.services.platform import store

logger = logging.getLogger(__name__)

KEEP = "__keep__"  # sent by the UI for a secret it did not change

reembed_job: Dict[str, Any] = {"status": "idle"}


class SettingsError(ValueError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.details = details or {}


def _field_type(key: str):
    return type(settings).model_fields[key].annotation


def coerce(key: str, value: Any) -> Any:
    t = _field_type(key)
    if value is None:
        return getattr(settings, key)
    if t is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if t is int:
        return int(value)
    if t is float:
        return float(value)
    return str(value)


def current_values() -> Dict[str, Any]:
    return {k: getattr(settings, k) for k in managed_keys()}


def _slot_values(values: Dict[str, Any], slot: str) -> Dict[str, Any]:
    s = MODEL_SLOTS[slot]
    return {f: values.get(s[f]) or "" for f in ("base_url", "api_key", "model")}


def apply(values: Dict[str, Any]) -> None:
    before = current_values()
    for k in managed_keys():
        if k in values:
            setattr(settings, k, coerce(k, values[k]))
    model_keys = {MODEL_SLOTS[s][f] for s in MODEL_SLOTS for f in ("base_url", "api_key", "model")}
    if any(before.get(k) != getattr(settings, k) for k in model_keys | {"LLM_MAX_TOKENS", "LLM_EDGE_MODEL"}):
        graphiti_client.configure()
    elif before.get("EPISODE_CONCURRENCY") != settings.EPISODE_CONCURRENCY:
        graphiti_client._episode_semaphore = None


async def load() -> None:
    """Startup: seed from env on first run, then apply the stored values."""
    stored, _ = await store.get_settings()
    if stored is None:
        stored = current_values()
        await store.save_settings(stored, good=True)
        logger.info("Settings store seeded from the environment")
    try:
        apply(stored)
    except Exception as e:
        logger.error(f"Stored settings failed to apply ({e}); falling back to last good")
        _, last_good = await store.get_settings()
        if last_good:
            apply(last_good)


def view() -> Dict[str, Any]:
    """Settings for the UI: secrets are never sent back, only whether they are set."""
    values = current_values()
    secrets_ = set(secret_keys())
    out_values = {}
    for k, v in values.items():
        if k in secrets_:
            out_values[k] = {"set": bool(v), "hint": f"…{v[-4:]}" if v and len(v) > 8 else ""}
        else:
            out_values[k] = v
    return {
        "values": out_values,
        "slots": {k: {kk: vv for kk, vv in s.items()} for k, s in MODEL_SLOTS.items()},
        "fields": FIELDS,
        "groups": GROUPS,
        "configured": graphiti_client.models_configured(),
        "reembed": reembed_job,
    }


# ------------------------------------------------------------------ checks

async def test_slot(slot: str, base_url: str, api_key: str, model: str) -> Dict[str, Any]:
    """Live call against one model slot. Never raises; returns {ok, ...}."""
    kind = MODEL_SLOTS[slot]["kind"]
    if not (base_url and model):
        return {"ok": False, "error": "Нужны base URL и модель"}
    started = time.monotonic()
    try:
        if kind == "llm":
            from openai import AsyncOpenAI

            client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none", timeout=60, max_retries=0)
            # Graphiti talks to the Responses API, so that is what must work
            resp = await client.responses.create(
                model=model, input="Reply with the single word OK.", max_output_tokens=256
            )
            text = (getattr(resp, "output_text", "") or "").strip()
            result = {"ok": True, "reply": text[:80]}
        elif kind == "embedding":
            from openai import AsyncOpenAI

            client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none", timeout=60, max_retries=0)
            resp = await client.embeddings.create(model=model, input=["проверка связи"])
            result = {"ok": True, "dimensions": len(resp.data[0].embedding)}
        else:
            reranker = RemoteRerankerClient(base_url=base_url, api_key=api_key or "none", model=model)
            ranked = await reranker.rank("столица Франции", ["Париж — столица Франции", "Кошки любят молоко"])
            await reranker.client.aclose()
            if not ranked:
                return {"ok": False, "error": "Реранкер вернул пустой ответ"}
            result = {"ok": True, "top": ranked[0][0][:40]}
    except Exception as e:
        message = str(e)
        if isinstance(e, httpx.HTTPStatusError):
            message = f"HTTP {e.response.status_code}: {e.response.text[:200]}"
        return {"ok": False, "error": message[:400]}
    result["ms"] = int((time.monotonic() - started) * 1000)
    return result


async def stored_embedding_dimensions() -> Optional[int]:
    result = await graphiti_client._driver.execute_query(
        "MATCH (n:Entity) WHERE n.name_embedding IS NOT NULL RETURN size(n.name_embedding) AS d LIMIT 1"
    )
    return result.records[0]["d"] if result.records else None


# ------------------------------------------------------------------- save

async def save(changes: Dict[str, Any], reembed: bool = False) -> Dict[str, Any]:
    current = current_values()
    new = dict(current)
    for k, v in changes.items():
        if k not in current:
            continue
        if k in secret_keys() and (v is None or v == KEEP):
            continue
        new[k] = coerce(k, v)

    changed_slots = [
        s for s in MODEL_SLOTS
        if _slot_values(new, s) != _slot_values(current, s) and _slot_values(new, s)["model"]
    ]
    checks = {}
    if changed_slots:
        results = await asyncio.gather(*(test_slot(s, **_slot_values(new, s)) for s in changed_slots))
        checks = dict(zip(changed_slots, results))
        failed = {s: r for s, r in checks.items() if not r["ok"]}
        if failed:
            raise SettingsError("Проверка моделей не прошла, ничего не сохранено", {"checks": checks})

    if "embedding" in changed_slots:
        stored_dims = await stored_embedding_dimensions()
        # Graphiti truncates vectors to embedding_dim before storing them
        limit = graphiti_client.client.embedder.config.embedding_dim
        new_dims = min(checks["embedding"].get("dimensions") or limit, limit)
        model_changed = new["EMBEDDING_MODEL"] != current["EMBEDDING_MODEL"]
        if stored_dims and (model_changed or new_dims != stored_dims) and not reembed:
            raise SettingsError(
                "Смена модели эмбеддингов: в памяти уже есть векторы другой модели. "
                "Подтвердите пересчёт всех векторов.",
                {"checks": checks, "needs_reembed": True, "stored_dimensions": stored_dims,
                 "new_dimensions": new_dims},
            )
    else:
        reembed = False

    previous = current
    try:
        apply(new)
    except Exception as e:
        apply(previous)
        raise SettingsError(f"Не удалось применить настройки: {e}", {"checks": checks})
    await store.save_settings(new, good=True)
    if reembed:
        asyncio.create_task(run_reembed())
    return {"ok": True, "checks": checks, "reembed_started": reembed}


async def restore_last_good() -> None:
    _, last_good = await store.get_settings()
    if not last_good:
        raise SettingsError("Нет сохранённой рабочей конфигурации")
    apply(last_good)
    await store.save_settings(last_good, good=True)


# ---------------------------------------------------------------- re-embed

_REEMBED_TARGETS = [
    ("entities", "MATCH (n:Entity) RETURN n.uuid AS id, n.name AS text",
     "UNWIND $rows AS row MATCH (n:Entity {uuid: row.id}) SET n.name_embedding = row.v"),
    ("facts", "MATCH ()-[r:RELATES_TO]->() RETURN r.uuid AS id, r.fact AS text",
     "UNWIND $rows AS row MATCH ()-[r:RELATES_TO {uuid: row.id}]->() SET r.fact_embedding = row.v"),
    ("communities", "MATCH (c:Community) RETURN c.uuid AS id, c.name AS text",
     "UNWIND $rows AS row MATCH (c:Community {uuid: row.id}) SET c.name_embedding = row.v"),
]


async def run_reembed(batch: int = 64) -> None:
    """Recompute every stored vector with the current embedding model."""
    if reembed_job.get("status") == "running":
        return
    reembed_job.clear()
    reembed_job.update({"status": "running", "done": 0, "total": 0, "started_at": time.time()})
    driver = graphiti_client._driver
    embedder = graphiti_client.client.embedder
    try:
        work = []
        for name, read_q, write_q in _REEMBED_TARGETS:
            res = await driver.execute_query(read_q)
            rows = [(r["id"], (r["text"] or "").replace("\n", " ")) for r in res.records if r["id"]]
            work.append((name, rows, write_q))
            reembed_job["total"] += len(rows)
        for name, rows, write_q in work:
            reembed_job["stage"] = name
            for i in range(0, len(rows), batch):
                chunk = rows[i:i + batch]
                vectors = await embedder.create_batch([t or " " for _, t in chunk])
                await driver.execute_query(
                    write_q, rows=[{"id": cid, "v": v} for (cid, _), v in zip(chunk, vectors)]
                )
                reembed_job["done"] += len(chunk)
        reembed_job["status"] = "done"
        logger.info(f"Re-embedding finished: {reembed_job['done']} vectors")
    except Exception as e:
        reembed_job["status"] = "error"
        reembed_job["error"] = str(e)[:400]
        logger.error(f"Re-embedding failed: {e}", exc_info=True)
