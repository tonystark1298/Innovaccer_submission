"""FastAPI application entrypoint."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import __version__
from .config import get_settings
from .db import SessionLocal, init_db
from .jobs import Worker
from .logging_conf import configure_logging, get_logger
from .routers import admin, health, ingest, members, metrics, outcomes

configure_logging()
log = get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    log.info("startup", version=__version__)
    worker = Worker(SessionLocal) if get_settings().queue_worker_enabled else None
    if worker:
        worker.start()
    yield
    if worker:
        worker.stop()
    log.info("shutdown")


app = FastAPI(
    title="Quillon Health Member Service",
    version=__version__,
    description=(
        "Ingests paginated member exports into tenant-scoped golden records "
        "and serves care-management agents. Re-ingesting the same export is a "
        "no-op."
    ),
    lifespan=lifespan,
)

app.include_router(health.router)
app.include_router(ingest.router)
app.include_router(members.router)
app.include_router(outcomes.router)
app.include_router(admin.router)
app.include_router(metrics.router)


@app.get("/", tags=["health"])
def root() -> dict:
    return {"service": "quillon-health", "version": __version__, "docs": "/docs"}
