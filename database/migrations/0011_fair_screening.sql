-- ============================================================================
-- Migration 0011: fair and transparent resume screening
--
-- Issue #96.
--
--   * candidates.screening_breakdown is what a match score is made of: the
--     skills found and missing, the experience gap, the rules' score and the
--     AI's reason (backend/resume_screening.py). Empty for applications that
--     were screened before.
--   * job_descriptions.blind_review hides who a new applicant is from
--     interviewers and recruiters until an assessment is scheduled.
--   * A low score only asks for a person's review, so 'Reject' becomes
--     'Needs Review'.
--
-- The release before this one never reads or writes the columns. It can still
-- save 'Reject' until it is replaced, so the check allows it.
-- ============================================================================

ALTER TABLE candidates ADD COLUMN screening_breakdown JSONB;
ALTER TABLE candidates
    ADD CONSTRAINT candidates_screening_breakdown_check
    CHECK (screening_breakdown IS NULL OR jsonb_typeof(screening_breakdown) = 'object');

ALTER TABLE candidates DROP CONSTRAINT candidates_shortlist_status_check;
ALTER TABLE candidates
    ADD CONSTRAINT candidates_shortlist_status_check
    CHECK (
        shortlist_status IS NULL
        OR shortlist_status IN ('High Match', 'Potential', 'Needs Review', 'Reject')
    );
UPDATE candidates SET shortlist_status = 'Needs Review' WHERE shortlist_status = 'Reject';

ALTER TABLE job_descriptions ADD COLUMN blind_review BOOLEAN NOT NULL DEFAULT FALSE;
