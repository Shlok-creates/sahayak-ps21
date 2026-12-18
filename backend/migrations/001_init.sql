-- 001_init.sql: Initial database schema and protections for PS21 Phase 1 (Zero seed data)

BEGIN;

-- Required extensions
CREATE EXTENSION IF NOT EXISTS vector;

-- Enum types
CREATE TYPE user_role AS ENUM ('admin', 'super_admin');
CREATE TYPE question_difficulty AS ENUM ('easy', 'medium', 'hard');
CREATE TYPE question_status AS ENUM ('draft', 'approved');
CREATE TYPE paper_export_type AS ENUM ('draft', 'final');
CREATE TYPE security_alert_type AS ENUM ('failed_login', 'prompt_injection');

-- 1. users
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    login_code_hash TEXT,
    pin_hash TEXT,
    role user_role NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    failed_login_count INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    institution_name TEXT NOT NULL,
    logo_url TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. syllabus_units
CREATE TABLE syllabus_units (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    subject TEXT NOT NULL,
    class_name TEXT NOT NULL,
    unit_title TEXT NOT NULL,
    unit_text TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3. learning_objectives
CREATE TABLE learning_objectives (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    unit_id UUID NOT NULL REFERENCES syllabus_units(id) ON DELETE CASCADE,
    objective_text TEXT NOT NULL,
    bloom_level TEXT NOT NULL
);

-- 4. questions
CREATE TABLE questions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    unit_id UUID NOT NULL REFERENCES syllabus_units(id) ON DELETE CASCADE,
    question_text TEXT NOT NULL,
    marks INTEGER NOT NULL,
    bloom_level TEXT NOT NULL,
    difficulty question_difficulty NOT NULL,
    difficulty_reason TEXT NOT NULL,
    source_file TEXT NOT NULL,
    source_unit TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    embedding vector(384),
    status question_status NOT NULL DEFAULT 'draft',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 5. past_papers
CREATE TABLE past_papers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    class_name TEXT NOT NULL,
    subject TEXT NOT NULL,
    year INTEGER NOT NULL,
    source_file TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 6. exported_paper_hashes
CREATE TABLE exported_paper_hashes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    paper_id UUID NOT NULL,
    export_type paper_export_type NOT NULL,
    sha256 TEXT NOT NULL,
    hmac_signature TEXT NOT NULL,
    approver_id UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_exported_paper_hashes_paper_export UNIQUE (paper_id, export_type)
);

-- 7. audit_log (append-only)
CREATE TABLE audit_log (
    id BIGSERIAL PRIMARY KEY,
    actor_id UUID,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 8. security_alerts
CREATE TABLE security_alerts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_type security_alert_type NOT NULL,
    escaped_source_id TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 9. prompt_hash_log (append-only)
CREATE TABLE prompt_hash_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    model_name TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 10. policy_acceptances
CREATE TABLE policy_acceptances (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    policy_version TEXT NOT NULL,
    accepted_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 11. risk_register
CREATE TABLE risk_register (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL,
    likelihood INTEGER NOT NULL CHECK (likelihood BETWEEN 1 AND 5),
    impact INTEGER NOT NULL CHECK (impact BETWEEN 1 AND 5),
    owner TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Indexes: all foreign keys, questions.text_sha256, and hnsw cosine index on questions.embedding
CREATE INDEX idx_learning_objectives_unit_id ON learning_objectives (unit_id);
CREATE INDEX idx_questions_unit_id ON questions (unit_id);
CREATE INDEX idx_exported_paper_hashes_approver_id ON exported_paper_hashes (approver_id);
CREATE INDEX idx_policy_acceptances_user_id ON policy_acceptances (user_id);
CREATE INDEX idx_questions_text_sha256 ON questions (text_sha256);
CREATE INDEX idx_questions_embedding_hnsw ON questions USING hnsw (embedding vector_cosine_ops);

-- Append-only enforcement on audit_log and prompt_hash_log
CREATE OR REPLACE FUNCTION prevent_append_only_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION '% is forbidden on append-only table %', TG_OP, TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_audit_log_append_only
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH STATEMENT
    EXECUTE FUNCTION prevent_append_only_mutation();

CREATE TRIGGER trg_prompt_hash_log_append_only
    BEFORE UPDATE OR DELETE ON prompt_hash_log
    FOR EACH STATEMENT
    EXECUTE FUNCTION prevent_append_only_mutation();

-- Row Level Security: enabled on EVERY table with NO permissive policies for anon/authenticated
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE syllabus_units ENABLE ROW LEVEL SECURITY;
ALTER TABLE learning_objectives ENABLE ROW LEVEL SECURITY;
ALTER TABLE questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE past_papers ENABLE ROW LEVEL SECURITY;
ALTER TABLE exported_paper_hashes ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE security_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE prompt_hash_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE policy_acceptances ENABLE ROW LEVEL SECURITY;
ALTER TABLE risk_register ENABLE ROW LEVEL SECURITY;

COMMIT;
