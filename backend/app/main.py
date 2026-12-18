"""FastAPI application entrypoint, router registration, and health check."""

from contextlib import asynccontextmanager
import logging

from fastapi import APIRouter, Depends, FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.export.routes import export_router, overview_router
from app.pipeline.nlp import warmup_embedding_model
from app.pipeline.routes import pipeline_router, reference_router
from app.security.deps import AccountDeactivatedError
from app.security.routes import admin_router, api_router, auth_router, security_router

settings = get_settings()
logging.basicConfig(level=settings.log_level.upper())
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Preload embedding model at server startup so Quick Question avoids cold-start latency."""
    try:
        load_ms = warmup_embedding_model()
        logger.info("Embedding model warmed up in %.1f ms", load_ms)
    except Exception as exc:
        logger.warning("Embedding model startup warmup failed: %s", exc)
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)

def _build_allowed_origins(raw_origin: str) -> list[str]:
    """Build CORS allowlist from FRONTEND_ORIGIN, keeping empty unset and pairing localhost/127.0.0.1."""
    origins: list[str] = []
    for item in raw_origin.split(","):
        cleaned = item.strip().rstrip("/")
        if not cleaned:
            continue
        if cleaned not in origins:
            origins.append(cleaned)
        if "://localhost" in cleaned:
            paired = cleaned.replace("://localhost", "://127.0.0.1", 1)
            if paired not in origins:
                origins.append(paired)
        elif "://127.0.0.1" in cleaned:
            paired = cleaned.replace("://127.0.0.1", "://localhost", 1)
            if paired not in origins:
                origins.append(paired)
    return origins


allowed_origins = _build_allowed_origins(settings.frontend_origin)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Paper-SHA256", "X-Paper-HMAC", "Content-Disposition"],
)


@app.exception_handler(AccountDeactivatedError)
def handle_account_deactivated(_request: Request, _exc: AccountDeactivatedError):
    """Return consistent 403 JSON payload when an account is deactivated."""
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"error": "account_deactivated"},
    )


health_router = APIRouter(tags=["health"])


@health_router.get("/health")
def health_check(db: Session = Depends(get_db)):
    """Verify application and PostgreSQL database connectivity."""
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "db": "ok"}
    except Exception as exc:
        logger.warning("Database health check failed: %s", exc)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "degraded", "db": "down"},
        )


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(api_router)
app.include_router(admin_router)
app.include_router(security_router)
app.include_router(pipeline_router)
app.include_router(reference_router)
app.include_router(export_router)
app.include_router(overview_router)


@app.get("/")
def root():
    """Return basic service status and interactive docs path."""
    return {"status": "ok", "service": "PS21 backend running", "docs": "/docs"}
