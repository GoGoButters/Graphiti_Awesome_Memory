from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from app.core.config import settings
from app.api.v1 import memory, admin, platform_admin, public
from datetime import datetime, timedelta, timezone
import asyncio
import logging

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# Background Retry Logic
from app.services.graphiti_client import graphiti_client


async def _retry_episode(ep: dict):
    from app.services.memory_service import process_episode

    metadata = dict(ep.get("metadata") or {})
    metadata.setdefault("source", "User Input")
    await process_episode(ep["user_id"], ep["content"], metadata, ep["uuid"])


async def retry_pending_episodes_loop():
    """
    Retry PendingEpisodes waiting longer than EPISODE_RETRY_AFTER_MINUTES.
    Each retry marks the node 'processing' (attempts+1), so an episode is never
    picked twice while running; after EPISODE_MAX_ATTEMPTS it becomes 'failed'.
    """
    # Wait for startup
    await asyncio.sleep(60)
    while True:
        try:
            logger.info("Checking for stuck pending episodes...")
            stuck_episodes = await graphiti_client.get_stuck_pending_episodes(
                minutes=settings.EPISODE_RETRY_AFTER_MINUTES
            )

            if stuck_episodes:
                logger.info(f"Found {len(stuck_episodes)} stuck episodes. Retrying...")
                for ep in stuck_episodes:
                    logger.info(f"Retrying episode {ep.get('uuid')} for user {ep.get('user_id')}")
                    asyncio.create_task(_retry_episode(ep))
            else:
                logger.info("No stuck episodes found.")

        except Exception as e:
            logger.error(f"Error in retry loop: {e}")

        await asyncio.sleep(settings.EPISODE_RETRY_AFTER_MINUTES * 60)


def _seconds_until_hour_utc(hour: int) -> float:
    now = datetime.now(timezone.utc)
    target = now.replace(hour=hour % 24, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def consolidation_loop():
    """Nightly sleep-time consolidation (see GraphitiWrapper.consolidate)."""
    while True:
        await asyncio.sleep(_seconds_until_hour_utc(settings.CONSOLIDATION_HOUR_UTC))
        try:
            await graphiti_client.consolidate()
        except Exception as e:
            logger.error(f"Consolidation failed: {e}")


async def backup_loop():
    """Nightly instance backup into BACKUP_DIR, newest BACKUP_KEEP kept."""
    from app.services.backup_service import BackupService, write_instance_backup

    while True:
        await asyncio.sleep(_seconds_until_hour_utc(settings.BACKUP_HOUR_UTC))
        try:
            result = await write_instance_backup(
                BackupService(graphiti_client.client.driver), settings.BACKUP_DIR, settings.BACKUP_KEEP
            )
            logger.info(f"Nightly backup written: {result['name']} {result['metadata']['counts']}")
        except Exception as e:
            logger.error(f"Nightly backup failed: {e}", exc_info=True)


async def platform_startup():
    """Settings, admin auth and profiles must be ready before requests are served."""
    from app.core import auth
    from app.services import settings_service
    from app.services.backup_service import BackupService
    from app.services.platform import store

    await store.ensure_schema()
    await settings_service.load()
    await auth.init_admin()
    created = await store.sync_groups(await BackupService(graphiti_client._driver).list_groups())
    if created:
        logger.info(f"Profiles created for existing memories: {created}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.mcp_server import mcp

    await platform_startup()
    # Startup maintenance runs in background so the API is available immediately
    background = [
        asyncio.create_task(graphiti_client.run_startup_maintenance()),
        asyncio.create_task(retry_pending_episodes_loop()),
    ]
    if settings.CONSOLIDATION_ENABLED:
        background.append(asyncio.create_task(consolidation_loop()))
    if settings.BACKUP_ENABLED:
        background.append(asyncio.create_task(backup_loop()))
    async with mcp.session_manager.run():
        yield
    for task in background:
        task.cancel()


app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url="/openapi.json",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# Add validation error handler to log details
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    # The body is not logged: it may carry model API keys or profile keys
    logger.warning(f"Validation error for {request.method} {request.url.path}: {exc.errors()}")
    return JSONResponse(status_code=422, content={"detail": exc.errors()})

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routers
app.include_router(public.router, prefix="/v1", tags=["memory v1"])
app.include_router(memory.router, prefix="/memory", tags=["legacy memory"])
app.include_router(platform_admin.router, prefix="/admin", tags=["admin"])
app.include_router(admin.router, prefix="/admin", tags=["admin"])


@app.get("/health")
async def health_check():
    return {"status": "ok", "configured": graphiti_client.models_configured()}


def _install_mcp():
    from app.mcp_server import mcp_routes

    for route in mcp_routes():
        app.router.routes.append(route)


def _install_ui():
    """Serve the built web UI (single-page app) from STATIC_DIR."""
    import os
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    root = settings.STATIC_DIR
    index = os.path.join(root, "index.html")
    if not root or not os.path.isfile(index):
        logger.info(f"No web UI at {root!r}, serving the API only")
        return
    if os.path.isdir(os.path.join(root, "assets")):
        app.mount("/assets", StaticFiles(directory=os.path.join(root, "assets")), name="assets")
    api_prefixes = ("v1/", "memory/", "admin/", "mcp", "docs", "redoc", "openapi.json", "health")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith(api_prefixes):
            raise HTTPException(status_code=404)
        candidate = os.path.realpath(os.path.join(root, path))
        if path and candidate.startswith(os.path.realpath(root)) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(index)


_install_mcp()
_install_ui()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
