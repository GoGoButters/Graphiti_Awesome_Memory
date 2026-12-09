"""
MCP endpoint (streamable HTTP, stateless) at /mcp.

Authenticate with the profile key: ``Authorization: Bearer gm_...``. The key
decides which memories the tools reach; tool descriptions are extended per
key with the memories and their descriptions, so the agent knows what is
where without an extra call.
"""
import logging
from typing import Optional

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.core.auth import ProfileContext, key_from_request, resolve_key
from app.services import memory_service as ms

logger = logging.getLogger(__name__)

INSTRUCTIONS = (
    "Long-term memory (knowledge graph). Call memory_recall before answering questions about past work, "
    "projects, people or decisions; save durable facts, decisions and results with memory_save "
    "(one fact per call, with a date). Do not save tool output, logs, diffs or secrets."
)


async def _profile(ctx: Optional[Context]) -> ProfileContext:
    request = None
    try:
        request = ctx.request_context.request if ctx else None
    except Exception:
        request = None
    profile = await resolve_key(key_from_request(request)) if request is not None else None
    if not profile:
        raise ValueError("Invalid or missing profile key")
    return profile


def _memories_note(p: ProfileContext) -> str:
    if not p.children:
        desc = p.profile.get("description") or ""
        return f"\n\nThis key uses the memory «{p.profile['name']}»" + (f": {desc}" if desc else ".")
    lines = [f"\n\nMemories of this key (main: «{p.profile['name']}»). Saved facts are routed to the matching "
             "memory automatically; pass `memory` to choose one explicitly:"]
    for c in p.children:
        lines.append(f"- «{c['name']}»: {c.get('description') or 'no description'}")
    return "\n".join(lines)


class ProfileMCP(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        try:
            p = await _profile(self.get_context())
        except Exception:
            return tools
        note = _memories_note(p)
        for t in tools:
            t.description = (t.description or "") + note
        return tools


mcp = ProfileMCP(
    "graphiti-memory",
    instructions=INSTRUCTIONS,
    stateless_http=True,
    json_response=True,
    # Access is decided by the profile key, not by the Host header
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

_RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


def _date(value: Optional[str]) -> str:
    return (value or "")[:10]


@mcp.tool(name="memory_recall", annotations=_RO)
async def memory_recall(query: str, limit: int = 8, history: bool = False, memory: str = "",
                        ctx: Context = None) -> str:
    """Search long-term memory: one ranked list of facts, raw records and topics.

    Each line carries its kind, date and memory. A fact is a stated fact of the
    graph, a record is the original text it came from (exact values live there),
    a topic is a cluster summary. Lines marked "probably outdated" were replaced
    by a newer record in the same answer.
    history=true also returns outdated facts with the period they were valid and
    their source ("how was it before", "what did we try", "why did it stop working").
    memory: search only one memory (by name).
    """
    p = await _profile(ctx)
    try:
        r = await ms.search(p, query, max(1, min(limit, 30)), history, memory or None)
    except ms.MemoryError_ as e:
        return f"Error: {e}"
    many = len(r["memories"]) > 1
    lines = []
    if r.get("no_data"):
        return (f"Nothing in memory answers '{query}': no fact or record is relevant enough. "
                "Say that the memory has no data instead of guessing.")
    if r.get("degraded"):
        lines.append("(ranking degraded: the reranker is unavailable, order is lexical only)")
    if r.get("no_direct_answer"):
        lines.append("No record states the answer directly; these are the closest related records.")
    results = r.get("results") or []
    if results:
        lines.append("## Results")
        for i, item in enumerate(results, 1):
            where = f" · {item['memory']}" if many and item.get("memory") else ""
            kind = {"fact": "fact", "episode": "record", "topic": "topic"}.get(item["kind"], item["kind"])
            if kind == "fact" and item.get("stale"):
                kind = "fact, outdated"
            if kind == "fact" and item.get("probably_outdated"):
                kind = "fact, probably outdated"
            date = f" · {_date(item.get('date'))}" if item.get("date") else ""
            text = (item.get("text") or "").replace("\n", " ")
            text = text[:500] if kind.startswith("topic") else text[:600]
            if item.get("probably_outdated") and kind == "record":
                kind = "record, probably outdated"
            lines.append(f"{i}. [{kind}{date}{where}] {text}")
        return "\n".join(lines)

    # Fallback for clients of the old shape (no ranked list)
    if r["topics"]:
        lines.append("## Topics")
        for t in r["topics"]:
            where = f" [{t['memory']}]" if many else ""
            summary = (t["summary"] or "").replace("\n", " ")[:300]
            lines.append(f"- **{t['name']}**{where}: {summary}")
    if r["facts"]:
        lines.append("## Facts")
        for f in r["facts"]:
            where = f" [{f['memory']}]" if many else ""
            if f["stale"]:
                period = f"{_date(f['valid_at']) or '?'} → {_date(f['invalid_at']) or '?'}"
                src = f" — source: {f['source']}" if f.get("source") else ""
                lines.append(f"- (outdated, valid {period}) {f['fact']}{where}{src}")
            else:
                lines.append(f"- {f['fact']}{where} ({_date(f['valid_at'] or f['created_at'])})")
    if r.get("episodes"):
        lines.append("## Sources")
        for e in r["episodes"]:
            where = f" [{e['memory']}]" if many else ""
            by = f", {e['agent']}" if e.get("agent") else ""
            text = (e["text"] or "").replace("\n", " ")[:400]
            lines.append(f"- {text}{where} ({_date(e['created_at'])}{by})")
    return "\n".join(lines) or f"Nothing found for '{query}'."


@mcp.tool(name="memory_save", annotations={"readOnlyHint": False, "destructiveHint": False,
                                            "idempotentHint": False, "openWorldHint": False})
async def memory_save(text: str, memory: str = "", ctx: Context = None) -> str:
    """Save a fact, decision or result to long-term memory.

    One self-contained fact per call, ≤1000 characters, with a date. For a change of
    state say what replaced what ("2026-11-30: X now runs via Z instead of Y, because …").
    Never save tool output, logs, diffs or secrets.
    """
    p = await _profile(ctx)
    try:
        r = await ms.write(p, text, memory or None)
    except ms.MemoryError_ as e:
        return f"Error: {e}"
    if r["id"] == "skipped":
        return "Skipped: too short to be a fact."
    routed = " (will be routed to the matching memory)" if not memory and p.children else ""
    return f"Saved to «{r['memory']}»{routed}."


@mcp.tool(name="memory_activity", annotations=_RO)
async def memory_activity(days: int = 3, ctx: Context = None) -> str:
    """What other agents recently wrote into the memories this key can read (one line each)."""
    p = await _profile(ctx)
    items = await ms.activity(p, days, 30)
    if not items:
        return f"No activity from other agents in the last {days} days."
    many = len(p.profiles) > 1
    return "\n".join(
        f"- {_date(i['at'])} {i['by'] or '?'}" + (f" → {i['memory']}" if many else "") + f": {i['text']}"
        for i in items
    )


@mcp.tool(name="memory_overview", annotations=_RO)
async def memory_overview(ctx: Context = None) -> str:
    """The memories this key reaches: what each holds and its main topics."""
    p = await _profile(ctx)
    out = []
    for m in await ms.overview(p):
        out.append(f"## {m['memory']} ({m['episodes']} records)")
        if m["description"]:
            out.append(m["description"])
        for t in m["topics"]:
            out.append(f"- **{t['name']}**: {t['summary'][:200]}")
    return "\n".join(out)


class _KeyAuth:
    """Reject requests without a valid profile key before they reach MCP."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            if not await resolve_key(key_from_request(Request(scope))):
                response = JSONResponse(
                    {"error": "invalid or missing profile key"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def mcp_routes():
    """Routes for the FastAPI app (/mcp and /mcp/); run mcp.session_manager.run() in the lifespan."""
    starlette_app = mcp.streamable_http_app()
    endpoint = next(r.endpoint for r in starlette_app.routes if getattr(r, "path", None) == "/mcp")
    wrapped = _KeyAuth(endpoint)
    return [Route("/mcp", endpoint=wrapped), Route("/mcp/", endpoint=wrapped)]
