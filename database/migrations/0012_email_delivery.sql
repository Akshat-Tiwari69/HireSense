-- ============================================================================
-- Migration 0012: email delivery reports and reminders
--
-- Issue #89.
--
--   * email_logs.provider_message_id is Resend's id of the email. Its delivery
--     reports (POST /api/webhooks/resend) name the email by it. Empty for
--     emails sent through SMTP, which reports nothing back.
--   * email_logs.status also allows 'delivered'.
--   * scheduled_assessments.time_zone is the zone the invitation showed the
--     time in, so that reminders show the same.
--
-- The release before this one never reads or writes the columns.
-- ============================================================================

ALTER TABLE email_logs ADD COLUMN provider_message_id TEXT;
CREATE UNIQUE INDEX idx_email_logs_provider_message_unique
    ON email_logs(provider_message_id) WHERE provider_message_id IS NOT NULL;

ALTER TABLE email_logs DROP CONSTRAINT email_logs_status_check;
ALTER TABLE email_logs
    ADD CONSTRAINT email_logs_status_check
    CHECK (status IN ('sent', 'delivered', 'failed', 'bounced'));

ALTER TABLE scheduled_assessments ADD COLUMN time_zone TEXT;
