-- ============================================================================
-- Migration 0004: each coding test's result
--
-- Reviewers read a candidate's code and its test results before they decide
-- (issue #65). Scoring already runs every test case; this keeps what each one
-- did, so a reviewer can see which tests passed, visible and hidden, and what
-- the code returned and printed.
--
--   * coding_submissions.test_results is a JSON object: the SHA-256 of the
--     code it describes (code_sha256) and one result per scored test case, in
--     the problem's order (cases). The application cuts each output to a few
--     thousand characters.
--   * Rows saved before this migration keep NULL; reviewers see their totals.
--
-- The release before this one never reads or writes the column, so it keeps
-- working on the new schema. If it ever saves over a row, the stored results
-- no longer match the code's hash, and reviewers are not shown them.
-- ============================================================================

ALTER TABLE coding_submissions ADD COLUMN test_results JSONB;

ALTER TABLE coding_submissions
    ADD CONSTRAINT coding_submissions_test_results_check
    CHECK (test_results IS NULL OR jsonb_typeof(test_results) = 'object');

COMMENT ON COLUMN coding_submissions.test_results IS
    'Each scored test case''s result, in order, with the SHA-256 of the code it describes.';
