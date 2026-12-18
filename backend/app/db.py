"""SQLAlchemy engine, session factory, and FastAPI database dependency."""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


def _normalize_database_url(url: str) -> str:
    """Normalize legacy postgres:// URLs for SQLAlchemy 2.0 compatibility."""
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


def create_db_engine() -> Engine:
    """Create the SQLAlchemy engine with a small pool suitable for Supabase Pooler."""
    settings = get_settings()
    database_url = _normalize_database_url(settings.database_url)
    return create_engine(
        database_url,
        pool_size=min(settings.db_pool_size, 1),
        max_overflow=min(settings.db_max_overflow, 3),
        pool_timeout=settings.db_pool_timeout,
        pool_pre_ping=True,
        pool_recycle=1800,
    )


engine = create_db_engine()
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a database session per request and ensure closure."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
