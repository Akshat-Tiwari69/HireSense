-- ============================================================================
-- Migration 0005: proctor session verdicts
--
-- The proctor who watched a session hands their conclusion to the hiring
-- reviewer (issue #66): the session was clear, needs review, or raised an
-- integrity concern, with notes such as "the second face was a poster on the
-- wall". Reviewers see it next to the session's integrity events before they
-- decide.
--
--   * One verdict per assessment. A proctor may change it until the hiring
--     decision is recorded; every change is written to audit_log, so this
--     table holds only the current verdict.
--   * The verdict lives in its own table rather than on assessments, so
--     nothing that reads assessments can show a proctor's notes by accident.
--
-- The release before this one never reads or writes the table, so it keeps
-- working on the new schema, and deleting an assessment deletes its verdict.
-- ============================================================================

CREATE TABLE proctoring_verdicts (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
    verdict TEXT NOT NULL,
    notes TEXT,
    proctor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT proctoring_verdicts_verdict_check CHECK (
        verdict IN ('clear', 'review_needed', 'integrity_concern')
    ),
    CONSTRAINT proctoring_verdicts_notes_check CHECK (
        notes IS NULL OR char_length(notes) BETWEEN 1 AND 2000
    )
);

COMMENT ON TABLE proctoring_verdicts IS
    'The assigned proctor''s conclusion about a session, shown to the hiring reviewer. Changes are in audit_log.';

CREATE UNIQUE INDEX idx_proctoring_verdicts_assessment_unique
    ON proctoring_verdicts(assessment_id);
CREATE INDEX idx_proctoring_verdicts_proctor ON proctoring_verdicts(proctor_id);
