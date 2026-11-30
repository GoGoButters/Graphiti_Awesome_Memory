"""
Write router: decides which memory of a profile family a record belongs to.

A parent profile's writes (without an explicit target) are routed: one LLM
call sees the record and the descriptions of the parent and its children and
returns the record as one or more self-contained parts, each assigned to a
memory. The descriptions are the routing instructions, so they should say
what belongs in a memory and what does not.

Safety: on any failure, an unparsable answer, or a split that drops much of
the text, the whole record stays in the parent memory unchanged.
"""
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

MAIN_DEFAULT = (
    "Всё, что не относится к другим хранилищам: личная жизнь, семья, люди и контакты, бизнес и деньги, "
    "планы, договорённости, предпочтения, события."
)

SYSTEM = """You route one memory record into memory stores of a personal knowledge graph.

Stores:
{stores}

Rules:
- Assign the record to the single best store. Split it ONLY if it clearly contains independent
  facts that belong to different stores; then every part must be self-contained (keep dates,
  names of projects/hosts/people, and context needed to understand it on its own).
- Keep the original wording and language. Do not summarize, do not add facts.
- Replace secrets (passwords, API keys, tokens, private keys) with [secret].
- Answer with JSON only: {{"parts": [{{"store": <number>, "text": "<part>"}}]}}"""


def _stores_block(main: Dict[str, Any], children: List[Dict[str, Any]]) -> str:
    lines = [f"0. «{main.get('name')}» (main): {main.get('description') or MAIN_DEFAULT}"]
    for i, c in enumerate(children, 1):
        lines.append(f"{i}. «{c.get('name')}»: {c.get('description') or 'no description'}")
    return "\n".join(lines)


def _parse(raw: str) -> Optional[List[Dict[str, Any]]]:
    if not raw:
        return None
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return None
    try:
        data = json.JSONDecoder().decode(match.group(0))
    except ValueError:
        return None
    parts = data.get("parts") if isinstance(data, dict) else None
    if not isinstance(parts, list):
        return None
    out = []
    for p in parts:
        if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"].strip():
            try:
                out.append({"store": int(p.get("store", 0)), "text": p["text"].strip()})
            except (TypeError, ValueError):
                return None
    return out or None


async def _ask(system: str, text: str) -> str:
    from openai import AsyncOpenAI

    model = settings.ROUTER_MODEL or settings.LLM_MODEL
    client = AsyncOpenAI(base_url=settings.LLM_BASE_URL, api_key=settings.LLM_API_KEY or "none",
                         timeout=90, max_retries=1)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    try:
        resp = await client.chat.completions.create(
            model=model, messages=messages, temperature=0, response_format={"type": "json_object"},
        )
    except Exception as e:
        logger.info(f"Router: json mode rejected ({e}); retrying without it")
        resp = await client.chat.completions.create(model=model, messages=messages, temperature=0)
    return resp.choices[0].message.content or ""


async def route(main: Dict[str, Any], children: List[Dict[str, Any]], text: str) -> Dict[str, Any]:
    """
    Returns {"parts": [{"group_id", "memory", "text"}], "fallback": reason|None, "ms"}.
    Never raises.
    """
    stores = [main] + list(children)
    whole = {"parts": [{"group_id": main["group_id"], "memory": main.get("name"), "text": text}]}
    if not children:
        return {**whole, "fallback": "no children", "ms": 0}
    started = time.monotonic()
    try:
        raw = await _ask(SYSTEM.format(stores=_stores_block(main, children)), text)
    except Exception as e:
        logger.warning(f"Router call failed, record stays in {main['group_id']}: {e}")
        return {**whole, "fallback": f"error: {str(e)[:200]}", "ms": int((time.monotonic() - started) * 1000)}
    ms = int((time.monotonic() - started) * 1000)
    parts = _parse(raw)
    if not parts or any(p["store"] < 0 or p["store"] >= len(stores) for p in parts):
        return {**whole, "fallback": "unparsable answer", "ms": ms, "raw": raw[:500]}
    if len(parts) > 1 and sum(len(p["text"]) for p in parts) < 0.5 * len(text):
        return {**whole, "fallback": "split dropped too much text", "ms": ms, "raw": raw[:500]}
    if len(parts) == 1:
        # Whole record: keep the original text (only the destination comes from the
        # model) unless the model masked a secret in it
        keep = parts[0]["text"] if "[secret]" in parts[0]["text"] and "[secret]" not in text else text
        parts = [{"store": parts[0]["store"], "text": keep}]
    result = [
        {"group_id": stores[p["store"]]["group_id"], "memory": stores[p["store"]].get("name"), "text": p["text"]}
        for p in parts
    ]
    return {"parts": result, "fallback": None, "ms": ms}
