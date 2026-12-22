-- ============================================================================
-- Migration 0009: coding drafts
--
-- Code a candidate has typed but not saved follows them to another browser or
-- device (issue #106). There is one row per assessment and language. A draft is
-- never scored, and finishing the assessment removes it.
--
-- The release before this one never reads or writes the table.
-- ============================================================================

CREATE TABLE coding_drafts (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
    problem_id INTEGER NOT NULL,
    language TEXT NOT NULL,
    code TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT coding_drafts_code_check CHECK (char_length(code) <= 100000)
);

CREATE UNIQUE INDEX idx_coding_drafts_assessment_language_unique
    ON coding_drafts(assessment_id, language);
