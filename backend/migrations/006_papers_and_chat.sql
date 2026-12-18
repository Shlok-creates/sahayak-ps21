-- 006_papers_and_chat.sql: Link course/year/class/division metadata and add append-only chat_messages

BEGIN;

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS full_name TEXT,
    ADD COLUMN IF NOT EXISTS country TEXT,
    ADD COLUMN IF NOT EXISTS organization_website TEXT;

ALTER TABLE uploads
    ADD COLUMN IF NOT EXISTS course_id INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS year_level TEXT,
    ADD COLUMN IF NOT EXISTS class_id INTEGER REFERENCES classes(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS division_id INTEGER REFERENCES divisions(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_uploads_course_id ON uploads (course_id);
CREATE INDEX IF NOT EXISTS idx_uploads_class_id ON uploads (class_id);
CREATE INDEX IF NOT EXISTS idx_uploads_division_id ON uploads (division_id);

ALTER TABLE papers
    ADD COLUMN IF NOT EXISTS course_id INTEGER REFERENCES courses(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS year_level TEXT,
    ADD COLUMN IF NOT EXISTS class_id INTEGER REFERENCES classes(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS division_id INTEGER REFERENCES divisions(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS escalated_by UUID REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS escalated_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS quality_card JSONB;

CREATE INDEX IF NOT EXISTS idx_papers_course_id ON papers (course_id);
CREATE INDEX IF NOT EXISTS idx_papers_class_id ON papers (class_id);
CREATE INDEX IF NOT EXISTS idx_papers_division_id ON papers (division_id);
CREATE INDEX IF NOT EXISTS idx_papers_escalated_by ON papers (escalated_by);

CREATE TABLE IF NOT EXISTS chat_messages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    source TEXT,
    question_id UUID,
    citations JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_user_created ON chat_messages (user_id, created_at DESC);

CREATE TRIGGER trg_chat_messages_append_only
    BEFORE UPDATE OR DELETE ON chat_messages
    FOR EACH STATEMENT
    EXECUTE FUNCTION prevent_append_only_mutation();

ALTER TABLE chat_messages ENABLE ROW LEVEL SECURITY;

COMMIT;
