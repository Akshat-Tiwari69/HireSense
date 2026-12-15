-- ============================================================================
-- Migration 0003: background tasks
--
-- Slow work leaves the request path (issue #73): reading uploaded documents
-- and calling the AI provider. A request records a task and answers at once;
-- a runner inside the application worker claims due tasks with
-- FOR UPDATE SKIP LOCKED, retries failures with backoff, and records the
-- outcome, which the admin dashboard shows.
--
--   * kind names the work and payload holds its input. result holds the
--     outcome for whoever polls the task.
--   * subject_type and subject_id name the record the task works on, such as
--     a candidates row, so pages can show that its analysis is still running.
--   * parent_id groups tasks: a bulk upload is one parent with a task per file.
--   * A runner refreshes heartbeat_at while it works. A running task whose
--     heartbeat stops (the worker restarted) is queued again.
--
-- The release before this one never reads or writes the table, so it keeps
-- working on the new schema.
-- ============================================================================

CREATE TABLE background_tasks (
    id SERIAL PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 5,
    parent_id INTEGER REFERENCES background_tasks(id) ON DELETE CASCADE,
    subject_type TEXT,
    subject_id INTEGER,
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    result JSONB,
    last_error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    run_after TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    locked_by TEXT,
    heartbeat_at TIMESTAMPTZ,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT background_tasks_kind_check CHECK (kind ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT background_tasks_status_check CHECK (
        status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')
    ),
    CONSTRAINT background_tasks_priority_check CHECK (priority BETWEEN 0 AND 9),
    CONSTRAINT background_tasks_attempts_check CHECK (
        max_attempts BETWEEN 1 AND 10 AND attempts BETWEEN 0 AND max_attempts
    ),
    CONSTRAINT background_tasks_subject_check CHECK (
        (subject_type IS NULL) = (subject_id IS NULL)
    ),
    CONSTRAINT background_tasks_finished_check CHECK (
        (status IN ('succeeded', 'failed', 'cancelled')) = (finished_at IS NOT NULL)
    )
);

COMMENT ON TABLE background_tasks IS
    'Slow work queued by requests (document reading, AI calls) and run by the application worker.';
COMMENT ON COLUMN background_tasks.priority IS
    '0 runs first. Work someone is waiting on outranks bulk work.';
COMMENT ON COLUMN background_tasks.run_after IS
    'A queued task is not claimed before this time; retries push it back.';
COMMENT ON COLUMN background_tasks.heartbeat_at IS
    'Refreshed while a runner works on the task; a stale heartbeat means the runner stopped.';

CREATE INDEX idx_background_tasks_due
    ON background_tasks(priority, run_after, id) WHERE status = 'queued';
CREATE INDEX idx_background_tasks_running
    ON background_tasks(heartbeat_at) WHERE status = 'running';
CREATE INDEX idx_background_tasks_subject
    ON background_tasks(subject_type, subject_id, id) WHERE subject_type IS NOT NULL;
CREATE INDEX idx_background_tasks_parent
    ON background_tasks(parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX idx_background_tasks_created_by ON background_tasks(created_by);
CREATE INDEX idx_background_tasks_status_created
    ON background_tasks(status, created_at DESC);
