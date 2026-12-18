"""Tests verifying database schema, RLS, append-only triggers, pgvector dim, and zero seed data."""

from pathlib import Path
import re
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import SessionLocal, engine

EXPECTED_TABLES = [
    "users",
    "syllabus_units",
    "learning_objectives",
    "questions",
    "past_papers",
    "exported_paper_hashes",
    "audit_log",
    "security_alerts",
    "prompt_hash_log",
    "policy_acceptances",
    "risk_register",
    "courses",
    "classes",
    "divisions",
    "chat_messages",
]


def test_all_tables_exist() -> None:
    """Every required table exists in the public schema."""
    with SessionLocal() as db:
        rows = db.execute(
            text(
                """
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = 'public'
                """
            )
        ).scalars().all()

    existing = set(rows)
    missing = [table for table in EXPECTED_TABLES if table not in existing]
    assert not missing, f"Missing tables: {missing}"


def test_rls_enabled_on_every_table() -> None:
    """Row Level Security is enabled on every required table with no permissive anon/auth policies."""
    with SessionLocal() as db:
        rows = db.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind = 'r'
                  AND c.relname = ANY(:tables)
                """
            ),
            {"tables": EXPECTED_TABLES},
        ).all()

        policies = db.execute(
            text(
                """
                SELECT tablename, policyname
                FROM pg_policies
                WHERE schemaname = 'public'
                  AND tablename = ANY(:tables)
                """
            ),
            {"tables": EXPECTED_TABLES},
        ).all()

    rls_by_table = {name: enabled for name, enabled in rows}
    for table in EXPECTED_TABLES:
        assert rls_by_table.get(table) is True, f"RLS is not enabled on table {table}"

    assert not policies, f"Unexpected permissive RLS policies found: {policies}"


def test_audit_log_is_append_only() -> None:
    """UPDATE and DELETE on audit_log raise a database error."""
    with SessionLocal() as db:
        with pytest.raises(DBAPIError):
            db.execute(text("UPDATE audit_log SET action = 'tampered'"))
        db.rollback()

        with pytest.raises(DBAPIError):
            db.execute(text("DELETE FROM audit_log"))
        db.rollback()


def test_questions_embedding_dimension_384() -> None:
    """questions.embedding column uses vector(384)."""
    with SessionLocal() as db:
        col_type = db.execute(
            text(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname = 'questions'
                  AND a.attname = 'embedding'
                  AND NOT a.attisdropped
                """
            )
        ).scalar_one_or_none()

    assert col_type == "vector(384)"


def test_users_table_has_zero_rows() -> None:
    """Zero seed data: running migrations in an isolated schema produces zero user rows."""
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
    migration_files = sorted(migrations_dir.glob("*.sql"))
    assert migration_files, "No migration SQL files found"

    for sql_file in migration_files:
        sql_text = sql_file.read_text(encoding="utf-8")
        if sql_file.name == "005_reference_lists.sql":
            for match in re.finditer(r"\bINSERT\s+INTO\s+([a-z_]+)", sql_text, re.IGNORECASE):
                assert match.group(1).lower() in {"courses", "classes", "divisions"}, (
                    f"Unexpected seed INSERT into {match.group(1)} in {sql_file.name}"
                )
        else:
            assert not re.search(r"\bINSERT\s+INTO\b", sql_text, re.IGNORECASE), (
                f"Seed INSERT found in {sql_file.name}"
            )

    temp_schema = f"ps21_seed_check_{uuid.uuid4().hex[:10]}"
    with engine.connect() as conn:
        conn.execution_options(isolation_level="AUTOCOMMIT")
        conn.execute(text(f"CREATE SCHEMA {temp_schema}"))
        try:
            conn.execute(text(f"SET search_path TO {temp_schema}, public, extensions"))
            for sql_file in migration_files:
                raw_sql = sql_file.read_text(encoding="utf-8")
                cleaned_lines = [
                    line
                    for line in raw_sql.splitlines()
                    if not re.match(
                        r"^\s*(BEGIN;|COMMIT;|CREATE\s+EXTENSION\b)",
                        line,
                        re.IGNORECASE,
                    )
                ]
                sql_body = "\n".join(cleaned_lines)
                # Execute ALTER TYPE statements separately in AUTOCOMMIT before transaction DDL
                alter_lines = [
                    line
                    for line in sql_body.splitlines()
                    if re.match(r"^\s*ALTER\s+TYPE\b", line, re.IGNORECASE)
                ]
                rest_lines = [
                    line
                    for line in sql_body.splitlines()
                    if not re.match(r"^\s*ALTER\s+TYPE\b", line, re.IGNORECASE)
                ]
                for stmt in alter_lines:
                    conn.execute(text(stmt))
                if any(l.strip() for l in rest_lines):
                    conn.execute(text("\n".join(rest_lines)))

            user_count = conn.execute(text(f"SELECT COUNT(*) FROM {temp_schema}.users")).scalar_one()
            q_count = conn.execute(text(f"SELECT COUNT(*) FROM {temp_schema}.questions")).scalar_one()
            p_count = conn.execute(text(f"SELECT COUNT(*) FROM {temp_schema}.papers")).scalar_one()
            assert user_count == 0
            assert q_count == 0
            assert p_count == 0
        finally:
            conn.execute(text("RESET search_path"))
            conn.execute(text(f"DROP SCHEMA IF EXISTS {temp_schema} CASCADE"))
