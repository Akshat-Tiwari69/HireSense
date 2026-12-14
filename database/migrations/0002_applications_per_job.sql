-- ============================================================================
-- Migration 0002: one application per person per job
--
-- A person may now apply to several jobs, once each (issue #68). Each
-- candidates row is one application: a person, identified by email, applying
-- to one job, with its own resume, scores, status and assessments.
--
--   * candidates.applied_job_id is the job applied to and never changes.
--     best_match_job_id stays the matcher's current suggestion.
--   * One application per email and job replaces one row per email.
--   * Every existing row becomes one application, for the job its latest
--     assessment was scheduled for, or else the job it was matched to.
--     sector_id is left as it is, so nobody gains or loses access.
--
-- The release before this one keeps working on the new schema. It sets only
-- best_match_job_id when it stores an application, and a trigger copies that
-- into applied_job_id, so applications it takes before the next deploy are
-- recorded correctly.
-- ============================================================================

ALTER TABLE candidates ADD COLUMN applied_job_id INTEGER;

ALTER TABLE candidates
    ADD CONSTRAINT candidates_applied_job_id_fkey
    FOREIGN KEY (applied_job_id)
    REFERENCES job_descriptions(id) ON DELETE SET NULL;

COMMENT ON TABLE candidates IS
    'One row per application: a person, identified by email, applying to one job.';
COMMENT ON COLUMN candidates.applied_job_id IS
    'The job this application is for. Set when the application is stored and never changed.';
COMMENT ON COLUMN candidates.best_match_job_id IS
    'The open job the matcher currently ranks highest for this resume; a suggestion only.';

UPDATE candidates AS application
SET applied_job_id = COALESCE(
    (
        SELECT pipeline.job_id
        FROM (
            SELECT schedule.job_id, schedule.created_at, schedule.id
            FROM scheduled_assessments AS schedule
            WHERE schedule.candidate_id = application.id
              AND schedule.job_id IS NOT NULL
            UNION ALL
            SELECT assessment.job_id, assessment.created_at, assessment.id
            FROM assessments AS assessment
            WHERE assessment.candidate_id = application.id
              AND assessment.job_id IS NOT NULL
        ) AS pipeline
        ORDER BY pipeline.created_at DESC, pipeline.id DESC
        LIMIT 1
    ),
    application.best_match_job_id
);

-- Older installs may also carry a plain unique constraint on email.
DO $$
DECLARE
    constraint_name TEXT;
BEGIN
    FOR constraint_name IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'candidates'::regclass
          AND contype = 'u'
          AND conkey = ARRAY[(
              SELECT attnum FROM pg_attribute
              WHERE attrelid = 'candidates'::regclass AND attname = 'email'
          )]::SMALLINT[]
    LOOP
        EXECUTE format('ALTER TABLE candidates DROP CONSTRAINT %I', constraint_name);
    END LOOP;
END
$$;

DROP INDEX IF EXISTS idx_candidates_email_lower_unique;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM candidates
        WHERE applied_job_id IS NOT NULL
        GROUP BY LOWER(email), applied_job_id
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION 'candidates holds more than one application from the same email for the same job; merge or delete the extra rows, then run the upgrade again';
    END IF;
END
$$;

CREATE UNIQUE INDEX idx_candidates_email_job_unique
    ON candidates(LOWER(email), applied_job_id);
CREATE INDEX idx_candidates_applied_job ON candidates(applied_job_id);

CREATE FUNCTION candidates_default_applied_job()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    NEW.applied_job_id := NEW.best_match_job_id;
    RETURN NEW;
END
$$;

COMMENT ON FUNCTION candidates_default_applied_job() IS
    'Records the matched job as the job applied to when an insert names no applied job, as releases before migration 0002 do.';

CREATE TRIGGER candidates_default_applied_job
    BEFORE INSERT ON candidates
    FOR EACH ROW
    WHEN (NEW.applied_job_id IS NULL)
    EXECUTE FUNCTION candidates_default_applied_job();
