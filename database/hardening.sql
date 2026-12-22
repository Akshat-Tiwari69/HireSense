-- ============================================================================
-- Supabase Data API hardening, re-applied after every upgrade
--
-- run_migration.py --upgrade runs this after the pending migrations, so every
-- table gets RLS and the hiresense_backend_access policy, the Data API roles
-- lose access, and a newly created hiresense_app login gets its grants. The
-- block below must stay identical to the end of schema_postgres.sql, and its
-- table list must match database/schema_contract.py (validate_schema.py checks
-- both). A new table goes in that list in both files.
-- ============================================================================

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
