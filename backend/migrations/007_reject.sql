-- 007_reject.sql: Super Admin reject paper with feedback (no seed data)

ALTER TYPE paper_status ADD VALUE IF NOT EXISTS 'rejected';

BEGIN;

ALTER TABLE papers
    ADD COLUMN IF NOT EXISTS rejected_by UUID REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS rejection_feedback TEXT;

CREATE INDEX IF NOT EXISTS idx_papers_rejected_by ON papers (rejected_by);

ALTER TABLE papers ENABLE ROW LEVEL SECURITY;

COMMIT;
