-- ============================================================================
-- Migration 0006: assessment settings per job
--
-- Each job can set its assessment's time limit, number and difficulty of
-- questions, score weights, recommendation thresholds and proctoring (issue
-- #88). They were constants before.
--
--   * job_descriptions.assessment_settings is what the job uses now.
--     scheduled_assessments keeps the copy made when an assessment was
--     scheduled, and assessments the copy it was started with, so editing a
--     job never changes an assessment that exists. The settings are described
--     and validated in backend/assessment_settings.py.
--   * NULL means the constants from before this migration, so existing rows
--     keep their time limit and scoring.
--   * An assessment's elapsed time is capped at its own time limit rather than
--     at 3600 seconds. For every existing row that is the same limit.
--
-- The release before this one never reads or writes the columns: it runs every
-- assessment for 60 minutes and saves NULL, which means exactly that.
-- ============================================================================

ALTER TABLE job_descriptions ADD COLUMN assessment_settings JSONB;
ALTER TABLE job_descriptions
    ADD CONSTRAINT job_descriptions_assessment_settings_check
    CHECK (assessment_settings IS NULL OR jsonb_typeof(assessment_settings) = 'object');

ALTER TABLE scheduled_assessments ADD COLUMN assessment_settings JSONB;
ALTER TABLE scheduled_assessments
    ADD CONSTRAINT scheduled_assessments_settings_check
    CHECK (assessment_settings IS NULL OR jsonb_typeof(assessment_settings) = 'object');

ALTER TABLE assessments ADD COLUMN assessment_settings JSONB;
ALTER TABLE assessments
    ADD CONSTRAINT assessments_settings_check
    CHECK (assessment_settings IS NULL OR jsonb_typeof(assessment_settings) = 'object');

ALTER TABLE assessments DROP CONSTRAINT assessments_time_elapsed_check;
ALTER TABLE assessments
    ADD CONSTRAINT assessments_time_elapsed_check
    CHECK (
        time_elapsed_seconds BETWEEN 0
        AND COALESCE((assessment_settings->>'duration_minutes')::INTEGER, 60) * 60
    );
