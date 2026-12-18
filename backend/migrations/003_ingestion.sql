-- 003_ingestion.sql: Phase 3 ingestion, multilingual NLP, two-tier PDR, and RAG tables (Zero seed data)

BEGIN;

CREATE TYPE upload_kind AS ENUM ('syllabus', 'question_bank', 'learning_objectives', 'past_paper');
CREATE TYPE upload_status AS ENUM ('parsed', 'rejected');
CREATE TYPE ask_source AS ENUM ('bank', 'draft');

-- Additive columns on questions
ALTER TABLE questions
    ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS approved_by UUID REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT 'en',
    ADD COLUMN IF NOT EXISTS needs_review BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_questions_created_by ON questions (created_by);
CREATE INDEX IF NOT EXISTS idx_questions_approved_by ON questions (approved_by);

-- uploads (append-only)
CREATE TABLE uploads (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    uploaded_by UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    kind upload_kind NOT NULL,
    file_name TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    class_name TEXT NOT NULL,
    subject TEXT NOT NULL,
    unit_title TEXT NOT NULL,
    row_count INTEGER NOT NULL DEFAULT 0,
    status upload_status NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_uploads_uploaded_by ON uploads (uploaded_by);

-- parent_sections (two-tier PDR parents)
CREATE TABLE parent_sections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    unit_id UUID NOT NULL REFERENCES syllabus_units(id) ON DELETE CASCADE,
    upload_id UUID NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    token_estimate INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_parent_sections_unit_id ON parent_sections (unit_id);
CREATE INDEX idx_parent_sections_upload_id ON parent_sections (upload_id);

-- chunks (PDR children)
CREATE TABLE chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_section_id UUID NOT NULL REFERENCES parent_sections(id) ON DELETE CASCADE,
    question_id UUID REFERENCES questions(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    embedding vector(384),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_chunks_parent_section_id ON chunks (parent_section_id);
CREATE INDEX idx_chunks_question_id ON chunks (question_id);
CREATE INDEX idx_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);

-- ask_log (append-only)
CREATE TABLE ask_log (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    query_text TEXT NOT NULL,
    query_english TEXT NOT NULL,
    answer_text TEXT NOT NULL,
    answer_language TEXT NOT NULL,
    source ask_source NOT NULL,
    detected_language TEXT NOT NULL,
    map_reduce_used BOOLEAN NOT NULL DEFAULT FALSE,
    latency_ms INTEGER NOT NULL,
    citations JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_ask_log_user_id ON ask_log (user_id);

-- Append-only triggers on uploads and ask_log
CREATE TRIGGER trg_uploads_append_only
    BEFORE UPDATE OR DELETE ON uploads
    FOR EACH STATEMENT
    EXECUTE FUNCTION prevent_append_only_mutation();

CREATE TRIGGER trg_ask_log_append_only
    BEFORE UPDATE OR DELETE ON ask_log
    FOR EACH STATEMENT
    EXECUTE FUNCTION prevent_append_only_mutation();

-- Row Level Security enabled with NO permissive policies for anon/authenticated
ALTER TABLE uploads ENABLE ROW LEVEL SECURITY;
ALTER TABLE parent_sections ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE ask_log ENABLE ROW LEVEL SECURITY;

COMMIT;
