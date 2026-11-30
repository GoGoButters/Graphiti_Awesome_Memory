"""
Legacy memory API (pre-profile clients pass user_id = group id).

Open with the global ADAPTER_API_KEY while clients migrate, or with a profile
key (then only the groups that key reaches). New clients use /v1 or /mcp.
Writes into a profile that has children are routed like /v1 writes.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException

from app.core.auth import LegacyAccess, get_api_key
from app.models.schemas import (
    MemoryAppendRequest,
    MemoryAppendResponse,
    MemoryQueryRequest,
    MemoryQueryResponse,
    MemorySummaryResponse,
)
from app.services import memory_service as ms
from app.services.graphiti_client import graphiti_client
from app.services.platform import store

router = APIRouter()
logger = logging.getLogger(__name__)

# Kept for callers that imported it from here
is_trivial_message = ms.is_trivial_message


@router.post("/append", response_model=MemoryAppendResponse)
async def append_memory(request: MemoryAppendRequest, access: LegacyAccess = Depends(get_api_key)):
    access.check_group(request.user_id)
    try:
        ms.require_models()
        metadata = dict(request.metadata or {})
        metadata.setdefault("role", request.role)
        if access.ctx is not None:
            metadata.update(written_by=access.ctx.id, agent=access.ctx.profile["name"])
        else:
            owner = await store.get_by_group(request.user_id)
            if owner:
                metadata.setdefault("written_by", owner["id"])
                if await store.children(owner["id"]):
                    metadata["route"] = True
        result = await ms.enqueue(request.user_id, request.text, metadata)
        return MemoryAppendResponse(ok=True, id=result["id"], created_ts=result["created_ts"])
    except ms.MemoryError_ as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        logger.error(f"Error in append_memory: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/query", response_model=MemoryQueryResponse)
async def query_memory(request: MemoryQueryRequest, access: LegacyAccess = Depends(get_api_key)):
    access.check_group(request.user_id)
    try:
        communities = [] if request.include_communities else None
        extra = {"communities_out": communities} if communities is not None else {}
        # A profile with children reads its whole family, as with its /v1 key
        owner = await store.get_by_group(request.user_id)
        if owner and not owner.get("parent_id"):
            children = await store.children(owner["id"])
            if children:
                extra["group_ids"] = [request.user_id] + [c["group_id"] for c in children]
        hits = await graphiti_client.search(
            request.user_id,
            request.query,
            request.limit,
            center_node_uuid=request.center_node_uuid,
            include_invalid=request.include_invalid,
            search_mode=request.search_mode,
            **extra,
        )
        return MemoryQueryResponse(hits=hits, total=len(hits), communities=communities or [])
    except Exception as e:
        logger.error(f"Error in query_memory: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/users/{user_id}/profile", response_model=MemorySummaryResponse)
async def get_user_profile(user_id: str, access: LegacyAccess = Depends(get_api_key)):
    """Graph-based overview without an LLM call (community summaries, else top entities)."""
    access.check_group(user_id)
    try:
        return MemorySummaryResponse(summary=await graphiti_client.get_summary(user_id))
    except Exception as e:
        logger.error(f"Error building profile for user {user_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/users/{user_id}/episodes")
async def get_user_episodes(user_id: str, limit: int = None, access: LegacyAccess = Depends(get_api_key)):
    access.check_group(user_id)
    try:
        episodes = await graphiti_client.get_user_episodes(user_id, limit=limit)
        return {"episodes": episodes, "total": len(episodes)}
    except Exception as e:
        logger.error(f"Error getting episodes for user {user_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
