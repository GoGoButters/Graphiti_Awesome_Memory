"""
REST API for agents. Authenticate with the profile key:
``Authorization: Bearer gm_...`` (or ``X-API-KEY: gm_...``).
The same key works for the MCP endpoint (/mcp).
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.auth import ProfileContext, require_profile
from app.services import memory_service as ms

router = APIRouter()


class WriteRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)
    memory: Optional[str] = Field(None, description="Target memory (name); default: own, or routed for a parent")


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    limit: int = Field(10, ge=1, le=50)
    history: bool = Field(False, description="Include outdated facts with their validity period and source")
    memory: Optional[str] = Field(None, description="Search one memory only")


def _wrap(fn):
    async def run(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ms.MemoryError_ as e:
            raise HTTPException(status_code=400, detail=str(e))
    return run


@router.get("/me")
async def me(ctx: ProfileContext = Depends(require_profile)):
    """The profile this key belongs to and the memories it reaches."""
    return {
        "profile": {k: ctx.profile.get(k) for k in ("id", "name", "description")},
        "memories": [
            {"name": p["name"], "description": p.get("description") or "",
             "role": "own" if p["id"] == ctx.id else "child"}
            for p in ctx.profiles
        ],
    }


@router.post("/memory")
async def write(req: WriteRequest, ctx: ProfileContext = Depends(require_profile)):
    """Save a fact or a note. Extraction runs in the background."""
    return await _wrap(ms.write)(ctx, req.text, req.memory)


@router.post("/search")
async def search(req: SearchRequest, ctx: ProfileContext = Depends(require_profile)):
    """Facts and topics relevant to the query, across the reachable memories."""
    return await _wrap(ms.search)(ctx, req.query, req.limit, req.history, req.memory)


@router.get("/activity")
async def activity(
    days: int = Query(3, ge=1, le=90),
    limit: int = Query(30, ge=1, le=100),
    ctx: ProfileContext = Depends(require_profile),
):
    """What other agents recently wrote into the reachable memories."""
    return {"items": await ms.activity(ctx, days, limit)}


@router.get("/overview")
async def overview(ctx: ProfileContext = Depends(require_profile)):
    """Every reachable memory with its description, size and main topics."""
    return {"memories": await ms.overview(ctx)}


@router.get("/episodes")
async def episodes(
    memory: Optional[str] = None,
    limit: int = Query(20, ge=1, le=200),
    ctx: ProfileContext = Depends(require_profile),
):
    """Recent raw episodes of one memory (default: own)."""
    return {"episodes": await _wrap(ms.episodes)(ctx, memory, limit)}
