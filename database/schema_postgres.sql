-- ============================================================================
-- HireSense canonical database schema (PostgreSQL / Supabase)
--
-- The complete current schema, for a fresh installation
-- (python backend/scripts/run_migration.py --schema); safe to run more than
-- once. It must always equal migrations/0001_baseline.sql plus every later
-- numbered migration: CI builds the schema both ways and compares them.
-- Existing installations upgrade with run_migration.py --upgrade.
--
-- Canonical names used by the application:
--   job_descriptions.created_by   (not created_by_id)
--   candidates.applied_job_id     (the job an application is for)
--   candidates.best_match_job_id  (the matcher's suggestion; not candidates.job_id)
--   audit_log                     (not admin_audit_log)
-- ============================================================================

-- ============================================================================
-- 1. CORE TABLES (no FK dependencies)
-- ============================================================================

-- Sectors: Organizational divisions (Engineering, Sales, Marketing, etc.)
CREATE TABLE IF NOT EXISTS sectors (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    email_alias TEXT UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Users: Authentication for interviewers, proctors, admins
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,               -- 'interviewer', 'admin', 'proctor', 'super_admin', 'sector_admin', 'recruiter'
    name TEXT NOT NULL,
    sector_id INTEGER REFERENCES sectors(id) ON DELETE RESTRICT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT users_role_check CHECK (
        role IN ('interviewer', 'admin', 'proctor', 'super_admin', 'sector_admin', 'recruiter')
    ),
    CONSTRAINT users_sector_scope_check CHECK (
        role NOT IN ('sector_admin', 'recruiter') OR sector_id IS NOT NULL
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_lower_unique
    ON users(LOWER(email));
CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);
CREATE INDEX IF NOT EXISTS idx_users_sector ON users(sector_id);

-- Candidates: one row per application, that is a person (identified by email)
-- applying to one job, with its own resume, match scores, status and assessments
CREATE TABLE IF NOT EXISTS candidates (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    resume_path TEXT NOT NULL,
    parsed_skills TEXT,                     -- JSON string: '["Python", "JavaScript"]'
    years_experience INTEGER,
    education TEXT,
    match_score INTEGER,                    -- 0-100
    shortlist_status TEXT,                  -- 'High Match', 'Potential', 'Needs Review'
    pros TEXT,                              -- Newline-separated strengths
    cons TEXT,                              -- Newline-separated weaknesses
    status TEXT NOT NULL DEFAULT 'pending', -- Application lifecycle state
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    best_match_job_id INTEGER,              -- FK added after job_descriptions table
    sector_id INTEGER REFERENCES sectors(id) ON DELETE SET NULL,
    applied_job_id INTEGER,                 -- FK added after job_descriptions table
    screening_breakdown JSONB,              -- What match_score is made of (resume_screening.py)
    CONSTRAINT candidates_years_experience_check CHECK (
        years_experience IS NULL OR years_experience >= 0
    ),
    CONSTRAINT candidates_match_score_check CHECK (
        match_score IS NULL OR match_score BETWEEN 0 AND 100
    ),
    CONSTRAINT candidates_screening_breakdown_check CHECK (
        screening_breakdown IS NULL OR jsonb_typeof(screening_breakdown) = 'object'
    ),
    CONSTRAINT candidates_shortlist_status_check CHECK (
        shortlist_status IS NULL
        OR shortlist_status IN ('High Match', 'Potential', 'Needs Review', 'Reject')
    ),
    CONSTRAINT candidates_status_check CHECK (
        status IN (
            'applied', 'absence_of_details', 'pending', 'under_review',
            'rejected', 'completed', 'hired'
        )
    )
);

-- One application per person and job.
CREATE UNIQUE INDEX IF NOT EXISTS idx_candidates_email_job_unique
    ON candidates(LOWER(email), applied_job_id);
CREATE INDEX IF NOT EXISTS idx_candidates_status ON candidates(status);
CREATE INDEX IF NOT EXISTS idx_candidates_shortlist_status ON candidates(shortlist_status);
CREATE INDEX IF NOT EXISTS idx_candidates_best_job ON candidates(best_match_job_id);
CREATE INDEX IF NOT EXISTS idx_candidates_sector ON candidates(sector_id);
CREATE INDEX IF NOT EXISTS idx_candidates_applied_job ON candidates(applied_job_id);

COMMENT ON TABLE candidates IS
    'One row per application: a person, identified by email, applying to one job.';
COMMENT ON COLUMN candidates.applied_job_id IS
    'The job this application is for. Set when the application is stored and never changed.';
COMMENT ON COLUMN candidates.best_match_job_id IS
    'The open job the matcher currently ranks highest for this resume; a suggestion only.';

-- Job Descriptions: Job postings with skills and requirements
CREATE TABLE IF NOT EXISTS job_descriptions (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT,
    required_skills TEXT,                   -- JSON or comma-separated skills
    min_experience INTEGER NOT NULL DEFAULT 0,
    department TEXT,
    work_mode TEXT NOT NULL DEFAULT 'On-Site',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- Extended columns (from job postings migration)
    sector_id INTEGER REFERENCES sectors(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'active',  -- 'active', 'paused', 'closed', 'draft'
    preferred_skills TEXT,                  -- JSON array
    salary_range TEXT,
    employment_type TEXT NOT NULL DEFAULT 'full-time', -- 'full-time', 'part-time', 'contract', 'internship'
    experience_level TEXT NOT NULL DEFAULT 'mid', -- 'junior', 'mid', 'senior', 'lead', 'principal'
    closes_at TIMESTAMPTZ,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    max_experience INTEGER,
    role_complexity_level TEXT NOT NULL DEFAULT 'intermediate',
    assessment_settings JSONB,              -- See backend/assessment_settings.py; NULL means the defaults
    blind_review BOOLEAN NOT NULL DEFAULT FALSE, -- Hide who applied until an assessment is scheduled
    CONSTRAINT job_descriptions_assessment_settings_check CHECK (
        assessment_settings IS NULL OR jsonb_typeof(assessment_settings) = 'object'
    ),
    CONSTRAINT job_descriptions_experience_check CHECK (
        min_experience >= 0
        AND (max_experience IS NULL OR max_experience >= min_experience)
    ),
    CONSTRAINT job_descriptions_status_check CHECK (
        status IN ('active', 'paused', 'closed', 'draft')
    ),
    CONSTRAINT job_descriptions_type_check CHECK (
        employment_type IN ('full-time', 'part-time', 'contract', 'internship')
    ),
    CONSTRAINT job_descriptions_experience_level_check CHECK (
        experience_level IN ('junior', 'mid', 'senior', 'lead', 'principal')
    ),
    CONSTRAINT job_descriptions_work_mode_check CHECK (
        work_mode IN ('Remote', 'On-Site', 'Hybrid')
    )
);

CREATE INDEX IF NOT EXISTS idx_job_descriptions_sector ON job_descriptions(sector_id);
CREATE INDEX IF NOT EXISTS idx_job_descriptions_status ON job_descriptions(status);
CREATE INDEX IF NOT EXISTS idx_job_descriptions_level ON job_descriptions(experience_level);
CREATE INDEX IF NOT EXISTS idx_job_descriptions_created_by ON job_descriptions(created_by);

-- Add candidates FKs to job_descriptions (after both tables exist)
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'candidates'::regclass
          AND conname = 'candidates_best_match_job_id_fkey'
    ) THEN
        ALTER TABLE candidates
            ADD CONSTRAINT candidates_best_match_job_id_fkey
            FOREIGN KEY (best_match_job_id)
            REFERENCES job_descriptions(id) ON DELETE SET NULL;
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'candidates'::regclass
          AND conname = 'candidates_applied_job_id_fkey'
    ) THEN
        ALTER TABLE candidates
            ADD CONSTRAINT candidates_applied_job_id_fkey
            FOREIGN KEY (applied_job_id)
            REFERENCES job_descriptions(id) ON DELETE SET NULL;
    END IF;
END
$$;

-- Releases before migration 0002 store an application with only
-- best_match_job_id; record that job as the one applied to.
CREATE OR REPLACE FUNCTION candidates_default_applied_job()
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

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger
        WHERE tgrelid = 'candidates'::regclass
          AND tgname = 'candidates_default_applied_job'
    ) THEN
        CREATE TRIGGER candidates_default_applied_job
            BEFORE INSERT ON candidates
            FOR EACH ROW
            WHEN (NEW.applied_job_id IS NULL)
            EXECUTE FUNCTION candidates_default_applied_job();
    END IF;
END
$$;

-- ============================================================================
-- 2. SCHEDULING & ASSESSMENT TABLES
-- ============================================================================

-- Scheduled Assessments
CREATE TABLE IF NOT EXISTS scheduled_assessments (
    id SERIAL PRIMARY KEY,
    candidate_id INTEGER NOT NULL,
    interviewer_id INTEGER NOT NULL,
    scheduled_time TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled', -- 'scheduled', 'in_progress', 'completed', 'cancelled'
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    access_token_hash TEXT NOT NULL,        -- SHA-256 lookup hash; raw capability is never stored
    started_at TIMESTAMPTZ,
    is_technical_role BOOLEAN NOT NULL DEFAULT true, -- If false, no coding questions
    questions_data JSONB,                   -- Pre-generated questions at schedule time
    job_id INTEGER REFERENCES job_descriptions(id) ON DELETE SET NULL,
    proctor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    assessment_settings JSONB,              -- The job's settings when this was scheduled
    time_zone TEXT,                         -- The zone the invitation showed the time in
    CONSTRAINT scheduled_assessments_settings_check CHECK (
        assessment_settings IS NULL OR jsonb_typeof(assessment_settings) = 'object'
    ),
    FOREIGN KEY (candidate_id) REFERENCES candidates(id) ON DELETE CASCADE,
    FOREIGN KEY (interviewer_id) REFERENCES users(id) ON DELETE RESTRICT,
    CONSTRAINT scheduled_assessments_status_check CHECK (
        status IN ('scheduled', 'in_progress', 'completed', 'cancelled')
    ),
    CONSTRAINT scheduled_assessments_access_token_hash_check CHECK (
        access_token_hash ~ '^[0-9a-f]{64}$'
    )
);

COMMENT ON COLUMN scheduled_assessments.access_token_hash IS
    'Irreversible SHA-256 lookup hash of the candidate assessment capability.';

CREATE INDEX IF NOT EXISTS idx_scheduled_assessments_candidate ON scheduled_assessments(candidate_id);
CREATE INDEX IF NOT EXISTS idx_scheduled_assessments_time ON scheduled_assessments(scheduled_time);
CREATE INDEX IF NOT EXISTS idx_scheduled_assessments_interviewer ON scheduled_assessments(interviewer_id);
CREATE INDEX IF NOT EXISTS idx_scheduled_assessments_job ON scheduled_assessments(job_id);
CREATE INDEX IF NOT EXISTS idx_scheduled_assessments_proctor ON scheduled_assessments(proctor_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scheduled_assessments_access_token_hash_unique
    ON scheduled_assessments(access_token_hash);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scheduled_assessments_candidate_active_unique
    ON scheduled_assessments(candidate_id)
    WHERE status IN ('scheduled', 'in_progress');

-- Assessments: Track each candidate's test
CREATE TABLE IF NOT EXISTS assessments (
    id SERIAL PRIMARY KEY,
    candidate_id INTEGER NOT NULL,
    job_id INTEGER,
    technical_score REAL,                   -- 0-100
    psychometric_score REAL,                -- 0-100
    overall_score REAL,                     -- Weighted average
    automated_recommendation TEXT,          -- Score-derived recommendation
    automated_rationale TEXT,               -- Score-derived explanation
    recommended_next_step TEXT,
    final_decision TEXT,                    -- Human decision: 'Hire' or 'No-Hire'
    final_rationale TEXT,
    proctoring_violations INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'in_progress', -- 'started', 'in_progress', 'completed'
    scheduled_assessment_id INTEGER,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    questions_data JSONB,                   -- Generated MCQ, coding, psychometric questions
    time_elapsed_seconds INTEGER NOT NULL DEFAULT 0, -- Elapsed time for resume functionality
    assessment_settings JSONB,              -- The schedule's settings when this was started
    CONSTRAINT assessments_settings_check CHECK (
        assessment_settings IS NULL OR jsonb_typeof(assessment_settings) = 'object'
    ),
    FOREIGN KEY (candidate_id) REFERENCES candidates(id) ON DELETE CASCADE,
    FOREIGN KEY (job_id) REFERENCES job_descriptions(id) ON DELETE SET NULL,
    CONSTRAINT assessments_scores_check CHECK (
        (technical_score IS NULL OR technical_score BETWEEN 0 AND 100)
        AND (psychometric_score IS NULL OR psychometric_score BETWEEN 0 AND 100)
        AND (overall_score IS NULL OR overall_score BETWEEN 0 AND 100)
    ),
    CONSTRAINT assessments_proctoring_violations_check CHECK (
        proctoring_violations >= 0
    ),
    CONSTRAINT assessments_status_check CHECK (
        status IN ('started', 'in_progress', 'completed')
    ),
    CONSTRAINT assessments_final_decision_check CHECK (
        final_decision IS NULL OR final_decision IN ('Hire', 'No-Hire')
    ),
    CONSTRAINT assessments_time_elapsed_check CHECK (
        time_elapsed_seconds BETWEEN 0
        AND COALESCE((assessment_settings->>'duration_minutes')::INTEGER, 60) * 60
    )
);

CREATE INDEX IF NOT EXISTS idx_assessments_candidate ON assessments(candidate_id);
CREATE INDEX IF NOT EXISTS idx_assessments_status ON assessments(status);
CREATE INDEX IF NOT EXISTS idx_assessments_job ON assessments(job_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_assessments_scheduled_unique
    ON assessments(scheduled_assessment_id)
    WHERE scheduled_assessment_id IS NOT NULL;

-- Link each assessment to at most one scheduled assessment
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'assessments'::regclass
          AND conname = 'fk_assessment_scheduled'
    ) THEN
        ALTER TABLE assessments
            ADD CONSTRAINT fk_assessment_scheduled
            FOREIGN KEY (scheduled_assessment_id)
            REFERENCES scheduled_assessments(id) ON DELETE SET NULL;
    END IF;
END
$$;


-- ============================================================================
-- 3. RESPONSE & SUBMISSION TABLES
-- ============================================================================

-- MCQ Responses
CREATE TABLE IF NOT EXISTS mcq_responses (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    selected_answer TEXT NOT NULL,
    is_correct BOOLEAN,
    time_spent INTEGER,                     -- Seconds
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE,
    CONSTRAINT mcq_responses_question_check CHECK (question_id > 0),
    CONSTRAINT mcq_responses_time_check CHECK (
        time_spent IS NULL OR time_spent >= 0
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_mcq_assessment_question_unique
    ON mcq_responses(assessment_id, question_id);

-- Coding Submissions
CREATE TABLE IF NOT EXISTS coding_submissions (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL,
    problem_id INTEGER NOT NULL,
    language TEXT NOT NULL,
    code TEXT NOT NULL,
    test_cases_passed INTEGER NOT NULL DEFAULT 0,
    total_test_cases INTEGER NOT NULL DEFAULT 0,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    test_results JSONB,                     -- Each scored case's result (#65)
    FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE,
    CONSTRAINT coding_submissions_counts_check CHECK (
        problem_id > 0
        AND test_cases_passed >= 0
        AND total_test_cases >= 0
        AND test_cases_passed <= total_test_cases
    ),
    CONSTRAINT coding_submissions_test_results_check CHECK (
        test_results IS NULL OR jsonb_typeof(test_results) = 'object'
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_coding_assessment_problem_unique
    ON coding_submissions(assessment_id, problem_id);

-- Code typed but not saved yet, one row per assessment and language. Never
-- scored, and removed when the assessment is finished.
CREATE TABLE IF NOT EXISTS coding_drafts (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
    problem_id INTEGER NOT NULL,
    language TEXT NOT NULL,
    code TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT coding_drafts_code_check CHECK (char_length(code) <= 100000)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_coding_drafts_assessment_language_unique
    ON coding_drafts(assessment_id, language);

COMMENT ON COLUMN coding_submissions.test_results IS
    'Each scored test case''s result, in order, with the SHA-256 of the code it describes.';

-- Psychometric Responses
CREATE TABLE IF NOT EXISTS psychometric_responses (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    trait TEXT NOT NULL,                     -- 'leadership', 'resilience', 'teamwork', etc.
    score INTEGER,                          -- 1-10 when scored
    scenario_response TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE,
    CONSTRAINT psychometric_responses_question_check CHECK (question_id > 0),
    CONSTRAINT psychometric_responses_score_check CHECK (score IS NULL OR score BETWEEN 1 AND 10)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_psychometric_assessment_question_unique
    ON psychometric_responses(assessment_id, question_id);


-- ============================================================================
-- 4. PROCTORING TABLES
-- ============================================================================

-- Proctoring Violations (active violation tracking)
CREATE TABLE IF NOT EXISTS proctoring_violations (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL,
    violation_type TEXT NOT NULL,            -- 'no_face', 'multiple_faces', 'tab_switch', 'copy_paste'
    description TEXT,
    screenshot_path TEXT,                   -- Private storage path, never public URL
    timestamp TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    severity TEXT NOT NULL DEFAULT 'medium', -- 'low', 'medium', 'high', 'critical'
    FOREIGN KEY (assessment_id) REFERENCES assessments(id) ON DELETE CASCADE,
    CONSTRAINT proctoring_violations_severity_check CHECK (
        severity IN ('low', 'medium', 'high', 'critical')
    )
);

CREATE INDEX IF NOT EXISTS idx_proctoring_violations_assessment ON proctoring_violations(assessment_id);

-- Proctor Session Verdicts: the assigned proctor's conclusion, one per assessment (#66)
CREATE TABLE IF NOT EXISTS proctoring_verdicts (
    id SERIAL PRIMARY KEY,
    assessment_id INTEGER NOT NULL REFERENCES assessments(id) ON DELETE CASCADE,
    verdict TEXT NOT NULL,                  -- 'clear', 'review_needed', 'integrity_concern'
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

CREATE UNIQUE INDEX IF NOT EXISTS idx_proctoring_verdicts_assessment_unique
    ON proctoring_verdicts(assessment_id);
CREATE INDEX IF NOT EXISTS idx_proctoring_verdicts_proctor ON proctoring_verdicts(proctor_id);


-- ============================================================================
-- 5. EMAIL & COMMUNICATION TABLES
-- ============================================================================

-- Email Logs
CREATE TABLE IF NOT EXISTS email_logs (
    id SERIAL PRIMARY KEY,
    recipient_email TEXT NOT NULL,
    recipient_name TEXT NOT NULL,
    email_type TEXT NOT NULL,               -- 'rejection', 'assessment_invitation', 'final_decision'
    subject TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'sent',    -- 'sent', 'delivered', 'failed', 'bounced'
    error_message TEXT,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    provider_message_id TEXT,               -- Resend's id; its delivery reports name the email by it
    CONSTRAINT email_logs_status_check CHECK (
        status IN ('sent', 'delivered', 'failed', 'bounced')
    )
);

CREATE INDEX IF NOT EXISTS idx_email_logs_recipient ON email_logs(recipient_email);
CREATE INDEX IF NOT EXISTS idx_email_logs_type ON email_logs(email_type);
CREATE INDEX IF NOT EXISTS idx_email_logs_status ON email_logs(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_email_logs_provider_message_unique
    ON email_logs(provider_message_id) WHERE provider_message_id IS NOT NULL;


-- ============================================================================
-- 6. JOB MATCHING & RBAC TABLES
-- ============================================================================

-- Candidate-Job Matches
CREATE TABLE IF NOT EXISTS candidate_job_matches (
    id SERIAL PRIMARY KEY,
    candidate_id INTEGER NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    job_id INTEGER NOT NULL REFERENCES job_descriptions(id) ON DELETE CASCADE,
    match_score INTEGER NOT NULL DEFAULT 0, -- 0-100
    skill_match_score INTEGER NOT NULL DEFAULT 0, -- 0-100
    experience_match_score INTEGER NOT NULL DEFAULT 0, -- 0-100
    ai_reasoning TEXT,
    status TEXT NOT NULL DEFAULT 'auto_matched', -- 'auto_matched', 'confirmed', 'rejected'
    matched_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at TIMESTAMPTZ,
    CONSTRAINT candidate_job_matches_scores_check CHECK (
        match_score BETWEEN 0 AND 100
        AND skill_match_score BETWEEN 0 AND 100
        AND experience_match_score BETWEEN 0 AND 100
    ),
    CONSTRAINT candidate_job_matches_status_check CHECK (
        status IN ('auto_matched', 'confirmed', 'rejected')
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_candidate_job_matches_candidate_job_unique
    ON candidate_job_matches(candidate_id, job_id);
CREATE INDEX IF NOT EXISTS idx_candidate_job_matches_job ON candidate_job_matches(job_id);
CREATE INDEX IF NOT EXISTS idx_candidate_job_matches_score ON candidate_job_matches(match_score DESC);
CREATE INDEX IF NOT EXISTS idx_candidate_job_matches_reviewed_by ON candidate_job_matches(reviewed_by);

-- Audit Log
CREATE TABLE IF NOT EXISTS audit_log (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    user_email TEXT,
    action TEXT NOT NULL,                   -- 'create_job', 'match_candidate', 'update_status'
    entity_type TEXT,                       -- 'job_posting', 'candidate', 'user'
    entity_id INTEGER,
    details JSONB,
    ip_address TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_audit_log_user ON audit_log(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_action ON audit_log(action);
CREATE INDEX IF NOT EXISTS idx_audit_log_entity ON audit_log(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log(created_at DESC);

-- ============================================================================
-- 7. CUSTOM QUESTION BANK TABLE
-- ============================================================================

-- Custom Question Bank: User-uploaded question files
CREATE TABLE IF NOT EXISTS custom_question_bank (
    id SERIAL PRIMARY KEY,
    original_filename VARCHAR(255) NOT NULL,
    file_path TEXT NOT NULL,
    questions_text TEXT NOT NULL,
    parsed_questions JSONB,
    uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    description TEXT,
    tags TEXT,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_custom_question_bank_uploaded_by
    ON custom_question_bank(uploaded_by);

-- The jobs and sectors whose assessments take questions from a bank
-- (backend/question_banks.py). A link names one job or one sector.
CREATE TABLE IF NOT EXISTS question_bank_links (
    id SERIAL PRIMARY KEY,
    bank_id INTEGER NOT NULL REFERENCES custom_question_bank(id) ON DELETE CASCADE,
    job_id INTEGER REFERENCES job_descriptions(id) ON DELETE CASCADE,
    sector_id INTEGER REFERENCES sectors(id) ON DELETE CASCADE,
    CONSTRAINT question_bank_links_target_check CHECK (
        num_nonnulls(job_id, sector_id) = 1
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_question_bank_links_job_unique
    ON question_bank_links(bank_id, job_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_question_bank_links_sector_unique
    ON question_bank_links(bank_id, sector_id);
CREATE INDEX IF NOT EXISTS idx_question_bank_links_job ON question_bank_links(job_id);
CREATE INDEX IF NOT EXISTS idx_question_bank_links_sector ON question_bank_links(sector_id);

-- Requests to the AI provider, for the monthly budget. No text, nobody's data.
CREATE TABLE IF NOT EXISTS ai_usage (
    id SERIAL PRIMARY KEY,
    task TEXT NOT NULL,
    model TEXT NOT NULL,
    outcome TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    cost_usd NUMERIC(12, 6),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ai_usage_outcome_check CHECK (outcome IN ('ok', 'unusable', 'failed'))
);

CREATE INDEX IF NOT EXISTS idx_ai_usage_created_at ON ai_usage(created_at);

-- Staff sessions ended by signing out, kept until their tokens have expired
-- (backend/user_db.py).
CREATE TABLE IF NOT EXISTS revoked_sessions (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_revoked_sessions_session_unique
    ON revoked_sessions(session_id);


-- ============================================================================
-- 8. BACKGROUND TASKS
-- ============================================================================

-- Slow work queued by requests and run by the application worker
-- (backend/background_tasks.py): document reading and AI calls.
CREATE TABLE IF NOT EXISTS background_tasks (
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

CREATE INDEX IF NOT EXISTS idx_background_tasks_due
    ON background_tasks(priority, run_after, id) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS idx_background_tasks_running
    ON background_tasks(heartbeat_at) WHERE status = 'running';
CREATE INDEX IF NOT EXISTS idx_background_tasks_subject
    ON background_tasks(subject_type, subject_id, id) WHERE subject_type IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_background_tasks_parent
    ON background_tasks(parent_id) WHERE parent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_background_tasks_created_by
    ON background_tasks(created_by);
CREATE INDEX IF NOT EXISTS idx_background_tasks_status_created
    ON background_tasks(status, created_at DESC);


-- ============================================================================
-- 9. SEED DATA
-- ============================================================================

INSERT INTO sectors (name, description, email_alias) VALUES
    ('Engineering', 'Software Engineering & Development', 'eng@company.com'),
    ('Sales', 'Sales & Business Development', 'sales@company.com'),
    ('Marketing', 'Marketing & Communications', 'marketing@company.com'),
    ('Human Resources', 'HR & People Operations', 'hr@company.com'),
    ('Finance', 'Finance & Accounting', 'finance@company.com'),
    ('Operations', 'Operations & Infrastructure', 'ops@company.com'),
    ('Design', 'Product & UX Design', 'design@company.com'),
    ('Data Science', 'Data Science & Analytics', 'data@company.com')
ON CONFLICT (name) DO NOTHING;


-- ============================================================================
-- 10. SUPABASE DATA API HARDENING
-- ============================================================================

-- HireSense accesses PostgreSQL exclusively through the Flask backend. Supabase
-- grants its Data API roles broad default privileges, so remove those grants and
-- enable RLS as defense in depth. The backend's direct postgres connection is
-- unaffected; a future direct-to-Supabase client must add explicit policies.
DO $$
DECLARE
    target_schema TEXT := current_schema();
    api_role TEXT;
    app_table TEXT;
BEGIN
    EXECUTE format('REVOKE ALL PRIVILEGES ON SCHEMA %I FROM PUBLIC', target_schema);

    FOR api_role IN
        SELECT rolname
        FROM pg_roles
        WHERE rolname = ANY (ARRAY['anon', 'authenticated'])
    LOOP
        EXECUTE format(
            'REVOKE USAGE ON SCHEMA %I FROM %I', target_schema, api_role
        );
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA %I FROM %I',
            target_schema, api_role
        );
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA %I FROM %I',
            target_schema, api_role
        );
        EXECUTE format(
            'REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA %I FROM %I',
            target_schema, api_role
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
            'REVOKE ALL PRIVILEGES ON TABLES FROM %I',
            target_schema, api_role
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
            'REVOKE ALL PRIVILEGES ON SEQUENCES FROM %I',
            target_schema, api_role
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
            'REVOKE ALL PRIVILEGES ON FUNCTIONS FROM %I',
            target_schema, api_role
        );
    END LOOP;

    FOREACH app_table IN ARRAY ARRAY[
        'sectors', 'users', 'job_descriptions', 'candidates',
        'scheduled_assessments', 'assessments', 'mcq_responses',
        'coding_submissions', 'psychometric_responses',
        'proctoring_violations', 'email_logs', 'candidate_job_matches',
        'audit_log', 'custom_question_bank', 'background_tasks',
        'proctoring_verdicts', 'question_bank_links', 'revoked_sessions',
        'coding_drafts', 'ai_usage'
    ]
    LOOP
        IF to_regclass(format('%I.%I', target_schema, app_table)) IS NOT NULL THEN
            EXECUTE format(
                'ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY',
                target_schema, app_table
            );
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hiresense_app')
               AND NOT EXISTS (
                   SELECT 1
                   FROM pg_policies
                   WHERE schemaname = target_schema
                     AND tablename = app_table
                     AND policyname = 'hiresense_backend_access'
               ) THEN
                EXECUTE format(
                    'CREATE POLICY hiresense_backend_access ON %I.%I '
                    'FOR ALL TO hiresense_app USING (true) WITH CHECK (true)',
                    target_schema, app_table
                );
            END IF;
        END IF;
    END LOOP;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hiresense_app') THEN
        EXECUTE format(
            'GRANT USAGE ON SCHEMA %I TO hiresense_app', target_schema
        );
        EXECUTE format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I '
            'TO hiresense_app', target_schema
        );
        EXECUTE format(
            'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO hiresense_app',
            target_schema
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
            'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO hiresense_app',
            target_schema
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
            'GRANT USAGE, SELECT ON SEQUENCES TO hiresense_app',
            target_schema
        );
    END IF;
END
$$;
