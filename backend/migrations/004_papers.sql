-- 004_papers.sql: Phase 4 exam paper generation, integrity HMACs, tamper alerts, and GRC (Zero seed data)

ALTER TYPE security_alert_type ADD VALUE IF NOT EXISTS 'tamper_suspected';

BEGIN;

CREATE TYPE paper_status AS ENUM ('draft', 'pending_approval', 'approved');

-- papers
CREATE TABLE papers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    created_by UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    class_name TEXT NOT NULL,
    subject TEXT NOT NULL,
    total_marks INTEGER NOT NULL,
    sets INTEGER NOT NULL CHECK (sets BETWEEN 1 AND 3),
    difficulty_easy_pct INTEGER NOT NULL,
    difficulty_medium_pct INTEGER NOT NULL,
    difficulty_hard_pct INTEGER NOT NULL,
    status paper_status NOT NULL DEFAULT 'draft',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    approved_by UUID REFERENCES users(id) ON DELETE SET NULL,
    approved_at TIMESTAMPTZ
);

CREATE INDEX idx_papers_created_by ON papers (created_by);
CREATE INDEX idx_papers_approved_by ON papers (approved_by);

-- paper_items
CREATE TABLE paper_items (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    paper_id UUID NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    set_label TEXT NOT NULL CHECK (set_label IN ('A', 'B', 'C')),
    position INTEGER NOT NULL,
    question_id UUID NOT NULL REFERENCES questions(id) ON DELETE RESTRICT,
    marks INTEGER NOT NULL,
    CONSTRAINT uq_paper_items_paper_set_pos UNIQUE (paper_id, set_label, position)
);

CREATE INDEX idx_paper_items_paper_id ON paper_items (paper_id);
CREATE INDEX idx_paper_items_question_id ON paper_items (question_id);

-- Additive updates to exported_paper_hashes
ALTER TABLE exported_paper_hashes
    ADD COLUMN IF NOT EXISTS export_file_name TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS is_final BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE exported_paper_hashes
    ADD CONSTRAINT fk_exported_paper_hashes_paper_id
    FOREIGN KEY (paper_id) REFERENCES papers(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS idx_exported_paper_hashes_paper_id
    ON exported_paper_hashes (paper_id);

CREATE TRIGGER trg_exported_paper_hashes_append_only
    BEFORE UPDATE OR DELETE ON exported_paper_hashes
    FOR EACH STATEMENT
    EXECUTE FUNCTION prevent_append_only_mutation();

-- Row Level Security enabled on new tables with NO permissive policies
ALTER TABLE papers ENABLE ROW LEVEL SECURITY;
ALTER TABLE paper_items ENABLE ROW LEVEL SECURITY;

COMMIT;
