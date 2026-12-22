-- ============================================================================
-- Migration 0007: question banks attached to jobs and sectors
--
-- An uploaded question bank supplies questions to the jobs it is attached to,
-- directly or through their sector (issue #87). Before, every active bank was
-- used for every job.
--
--   * A link names one job or one sector, never both. Deleting the bank, the
--     job or the sector removes the link.
--   * Existing banks start without links, so an administrator chooses where
--     each one is used.
--
-- The release before this one never reads or writes the table. It keeps using
-- every active bank for every job.
-- ============================================================================

CREATE TABLE question_bank_links (
    id SERIAL PRIMARY KEY,
    bank_id INTEGER NOT NULL REFERENCES custom_question_bank(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES job_descriptions(id) ON DELETE CASCADE,
    sector_id INTEGER REFERENCES sectors(id) ON DELETE CASCADE,
    CONSTRAINT question_bank_links_target_check CHECK (
        num_nonnulls(job_id, sector_id) = 1
    )
);

CREATE UNIQUE INDEX idx_question_bank_links_job_unique
    ON question_bank_links(bank_id, job_id);
CREATE UNIQUE INDEX idx_question_bank_links_sector_unique
    ON question_bank_links(bank_id, sector_id);
CREATE INDEX idx_question_bank_links_job ON question_bank_links(job_id);
CREATE INDEX idx_question_bank_links_sector ON question_bank_links(sector_id);
