"""FastAPI application — NetVisor backend."""

import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from src.config import APP_VERSION, settings
from src.db.engine import engine
from src.db.migrations import run_auto_migrations
from src.db.models import Base
from src.logging import get_logger, setup_logging

# Initialize logging
setup_logging()
logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create database tables on startup and clean expired sessions.

    NOTE: WSGI deployments (Passenger/a2wsgi) never fire ASGI lifespan,
    so startup_init() is also called at import time below — both paths
    are idempotent.
    """
    logger.info("Starting NetVisor backend")
    startup_init()
    yield
    logger.info("Shutting down NetVisor backend")


def startup_init():
    """Idempotent startup work: auto-migrate, ensure tables, clean sessions."""
    # Auto-migrate BEFORE create_all: create_all() only creates missing
    # tables, it never alters existing ones — an outdated DB must be brought
    # to alembic head first (issue #7: the v1.8.0 prod deploy broke exactly
    # this way). Single call site for BOTH entry points: the lifespan below
    # (uvicorn/Docker) and the import-time call (Passenger imports this
    # module, running startup_init() at module scope).
    run_auto_migrations()
    Base.metadata.create_all(bind=engine)
    logger.info("Database tables ensured")

    # Clean up expired anonymous sessions on startup
    from src.db.engine import SessionLocal
    from src.services.cleanup import cleanup_expired_sessions
    db = SessionLocal()
    try:
        cleaned = cleanup_expired_sessions(db)
        if cleaned:
            logger.info("Startup cleanup: removed %d expired sessions", cleaned)
        # Slice 4: capture-artifact retention (capture_retention_days,
        # 0 = infinite no-op) — raw chunk files of finalized missions past
        # the horizon are removable once their session exists in pcapstore.
        from src.services.capture_lifecycle import sweep_capture_artifacts

        pruned = sweep_capture_artifacts(db)
        if pruned["files_removed"]:
            logger.info(
                "Startup cleanup: pruned %d capture artifact file(s) for missions %s",
                pruned["files_removed"],
                pruned["missions"],
            )
    finally:
        db.close()

    # The dialer thread must exist from STARTUP, not from the first
    # mission: it owns the periodic agent liveness probe, and its lazy
    # first creation (the mission notify hooks) would defer the first
    # liveness sweep until the first mission — after a fresh boot with
    # no missions, idle agents would show a stale "offline" forever.
    # Idempotent (the notify hooks reuse the same singleton) and never
    # raises; a start failure is logged loudly and retried lazily.
    from src.services.dialer import ensure_dialer_started

    ensure_dialer_started()

    # External-CA config validation (issue #36): every capture-PKI config
    # problem is reported loudly AT BOOT, not only lazily on the first
    # CSR/dial. Config-level only — no material is read or generated
    # here (the auto-CA generation keeps its documented first-use
    # timing). Never raises: startup continues like every other startup
    # step, and the lazy enforcement in capture_ca.py remains the hard
    # gate (a config fixed mid-run is picked up there).
    from src.services.capture_ca import validate_external_ca_config

    for problem in validate_external_ca_config():
        logger.error("CAPTURE PKI CONFIG: %s", problem)


# Import-time init — required for WSGI deployments (no lifespan there)
startup_init()


app = FastAPI(
    title="NetVisor API",
    version=APP_VERSION,
    description="PCAP parsing and network topology API",
    lifespan=lifespan,
)


# ── Request logging middleware ──────────────────────────────────────────

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log every HTTP request with method, path, status and duration."""
    request_id = uuid.uuid4().hex[:8]
    method = request.method
    path = request.url.path

    # Don't log health checks or static noise
    if path == "/health":
        return await call_next(request)

    logger.info("[%s] %s %s - started", request_id, method, path)

    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("[%s] %s %s - unhandled exception", request_id, method, path)
        raise

    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info(
        "[%s] %s %s - %d (%.1fms)",
        request_id, method, path, response.status_code, elapsed_ms,
    )
    return response


# ── CORS ────────────────────────────────────────────────────────────────

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Routes ──────────────────────────────────────────────────────────────

from src.api.routes import ai, auth, capture, config, pcap, sessions, users  # noqa: E402

app.include_router(ai.router, prefix="/api", tags=["ai"])
app.include_router(auth.router, prefix="/api", tags=["auth"])
app.include_router(capture.router, prefix="/api", tags=["capture"])
app.include_router(config.router, prefix="/api", tags=["config"])
app.include_router(pcap.router, prefix="/api", tags=["pcap"])
app.include_router(sessions.router, prefix="/api", tags=["sessions"])
app.include_router(users.router, prefix="/api", tags=["users"])


@app.get("/health")
def health():
    return {"status": "ok"}


# ── Static frontend (production deploy) ─────────────────────────────────
# When NETVISOR_STATIC_DIR points to a built frontend (dist/), serve it at "/"
# so one domain hosts both the API and the UI. Mounted last — API routes win.

from pathlib import Path  # noqa: E402

from fastapi.staticfiles import StaticFiles  # noqa: E402

_static_dir = Path(settings.static_dir) if settings.static_dir else None
if _static_dir and _static_dir.is_dir():
    app.mount("/", StaticFiles(directory=str(_static_dir), html=True), name="frontend")
