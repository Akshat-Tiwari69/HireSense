-- ============================================================================
-- Migration 0008: signed-out staff sessions
--
-- Staff tokens are renewed while someone works (issue #83), so signing out must
-- end a session on the server and not only in the browser. A row names one
-- signed-out session until its tokens would have expired anyway; the sign-out
-- that follows removes rows past that time.
--
-- The release before this one never reads or writes the table.
-- ============================================================================

CREATE TABLE revoked_sessions (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX idx_revoked_sessions_session_unique
    ON revoked_sessions(session_id);
