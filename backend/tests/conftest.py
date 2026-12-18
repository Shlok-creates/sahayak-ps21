"""Pytest fixtures isolating DB tests and LLM keys from live environment side effects."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import engine, get_db
from app.main import app
import app.security.injection_guard as injection_guard_mod


@pytest.fixture(autouse=True)
def _isolate_llm_env(monkeypatch):
    """Ensure unit tests default to empty LLM keys rather than calling external APIs from .env."""
    for var in (
        "LLM_API_KEY_PRIMARY",
        "LLM_API_KEY_SECONDARY",
        "LLM_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_KEY_BACKUP",
    ):
        monkeypatch.setenv(var, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def isolated_db(monkeypatch):
    """Run a test inside a rolled-back outer transaction using PostgreSQL savepoints."""
    conn = engine.connect()
    outer_tx = conn.begin()
    test_session_factory = sessionmaker(
        bind=conn,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    session = test_session_factory()

    def _override_get_db():
        yield session

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(injection_guard_mod, "SessionLocal", test_session_factory)
    try:
        yield session
    finally:
        app.dependency_overrides.clear()
        session.close()
        outer_tx.rollback()
        conn.close()
