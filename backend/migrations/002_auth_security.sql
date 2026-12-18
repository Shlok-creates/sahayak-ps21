-- 002_auth_security.sql: Additive Phase 2 authentication & security schema updates (Zero seed data)

BEGIN;

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0;

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_unique
    ON users (username);

COMMIT;
