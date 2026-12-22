# Database contract

HireSense has one PostgreSQL contract: [`schema_contract.py`](schema_contract.py)
defines the exact 17 tables, columns, constraints, indexes, foreign keys, and
timezone-aware timestamps that must exist. [`schema_postgres.sql`](schema_postgres.sql)
is the matching fresh-install schema, and the numbered files in
[`migrations/`](migrations) take existing databases to it. The migration command
also keeps its own `schema_migrations` history table, which is not one of the 16.

## Supported tables

```text
sectors                    users
candidates                 job_descriptions
scheduled_assessments      assessments
mcq_responses              coding_submissions
psychometric_responses     proctoring_violations
proctoring_verdicts        email_logs
candidate_job_matches      audit_log
custom_question_bank       question_bank_links
background_tasks           revoked_sessions
coding_drafts              ai_usage
```

`job_descriptions` is the historical database name for job postings. The
application uses these canonical names:

| Canonical object | Removed legacy alias |
| --- | --- |
| `job_descriptions.created_by` | `created_by_id` |
| `candidates.applied_job_id` (the job an application is for) and `candidates.best_match_job_id` (the matcher's suggestion) | `candidates.job_id` |
| `assessments.scheduled_assessment_id` | `scheduled_assessments.assessment_id` |
| `assessments.automated_recommendation` and `final_decision` | overloaded `assessments.decision` |
| `assessments.automated_rationale` and `final_rationale` | overloaded `assessments.rationale` |
| `assessments.recommended_next_step` | `assessments.hiring_recommendation` |
| `proctoring_violations.screenshot_path` | `screenshot_url` |
| `scheduled_assessments.access_token_hash` | raw `access_token` storage |
| `audit_log` | `admin_audit_log` |

The schedule/session relationship is one-way. An assessment optionally points
to its schedule through `assessments.scheduled_assessment_id`; a unique index
allows at most one assessment for a schedule. There is no reverse assessment
column on `scheduled_assessments`.

## Install and upgrade

Run from the repository root. The command prefers `DATABASE_ADMIN_URL` and
falls back to `DATABASE_URL`.

```powershell
# Empty database: install the current schema and record every migration
python backend/scripts/run_migration.py --schema

# Installed database: apply the migrations it has not run yet
python backend/scripts/run_migration.py --upgrade

# What is applied and what is pending (changes nothing)
python backend/scripts/run_migration.py --status
```

Migrations are the numbered files in [`migrations/`](migrations).
`0001_baseline.sql` is the schema of December 2026, when tracking started, and
each later `NNNN_name.sql` is one change. `--upgrade` runs the pending ones in
order and records each in the `schema_migrations` table with its SHA-256. It
refuses a database whose applied files have changed since, one that has
migrations this checkout lacks, and gaps. Everything runs in one transaction
under an advisory lock, together with the hardening below and the full contract
check, so a failure rolls the whole run back.

A database installed before tracking has no `schema_migrations` table, and
`--upgrade` refuses it. The script that adopted such databases was removed once
production was tracked; to adopt one, run `--upgrade` from commit `07337ac`
first.

After the migrations, `--upgrade` re-applies [`hardening.sql`](hardening.sql), so
every table has RLS and its `hiresense_backend_access` policy, the Data API roles
have no access, and a newly created `hiresense_app` login gets its grants.
`hiresense_app` may only read `schema_migrations`.

Historical duplicate active schedules, assessment links, responses, or
candidate/job matches must be resolved explicitly before their unique indexes
can be installed.

## Change the schema

1. Add `migrations/NNNN_short_name.sql`, numbered after the newest file. Write
   plain SQL without `BEGIN` or `COMMIT` (the command owns the transaction) and
   without `CONCURRENTLY`. Keep the running release working: add and backfill
   first, and drop or rename only in a later release.
2. Make the same change in `schema_postgres.sql`. A new table also goes in the
   table list of `hardening.sql` and of the identical block at the end of
   `schema_postgres.sql`.
3. Update [`schema_contract.py`](schema_contract.py).
4. Set `REQUIRED_SCHEMA_VERSION` in `backend/schema_version.py` to the new number.
5. Run the integration check below against a disposable database.

Never edit a migration once it has been applied anywhere; add another one.

A release whose `REQUIRED_SCHEMA_VERSION` is newer than the database answers
`/api/health/ready` with 503 and `"schema": "behind"`, so the deploy script rolls
it back. Apply migrations before merging; `deploy/README.md` has the steps.

## Validate

The static check needs no database:

```powershell
python database/validate_schema.py
```

It checks the contract, the migration files (names, numbering, no transaction
control), that `REQUIRED_SCHEMA_VERSION` is the newest migration, and that
`hardening.sql` matches `schema_postgres.sql`.

The integration check must use a disposable PostgreSQL database. It works in
temporary schemas that it drops afterwards, and touches nothing else. It applies
the fresh schema twice. Then it builds the schema two ways (a fresh install and
a tracked version 1 upgraded), checks that an untracked baseline is refused,
compares their catalogs
(columns, defaults, constraints, indexes, RLS, policies, grants, sequences,
triggers and functions), and checks that an edited or unknown migration is
refused.

```powershell
python database/validate_schema.py --database-url postgresql://user:password@host/database
```

`SCHEMA_TEST_DATABASE_URL` may replace the command-line URL. CI runs it on
PostgreSQL 16 with Supabase's `anon` and `authenticated` roles, and also runs
`--schema`, `--upgrade` and `--status` against an empty database.

## Runtime security

The Flask backend connects directly to PostgreSQL. In production,
`DATABASE_URL` should use the non-administrative `hiresense_app` role;
`DATABASE_ADMIN_URL` is reserved for schema work. Both URLs must set
`sslmode=verify-full` and point `sslrootcert` at Supabase's downloaded CA so
libpq verifies the certificate chain and hostname.

All 17 tables have RLS enabled. Supabase Data API roles `anon` and
`authenticated` have no public-schema or table privileges. When
`hiresense_app` exists, each table receives the `hiresense_backend_access`
policy plus only the table/sequence privileges needed by the backend. This is
defence in depth: request-level authorization remains in Flask.

User and candidate email uniqueness is case-insensitive through unique indexes
on `LOWER(email)`. All application timestamps are `TIMESTAMPTZ`.

## Removed legacy objects

The canonical contract rejects these tables:

```text
admin_audit_log    proctoring_events    questions    sector_email_configs
```

It also rejects duplicate/stale columns including `users.permissions`,
`candidates.parsed_skills_json`, `coding_submissions.execution_time`,
`coding_submissions.error_message`, `custom_question_bank.filename`, the old
job/candidate aliases above, the overloaded assessment decision fields, the
misnamed screenshot URL field, and the former streaming/reverse-link columns
on `scheduled_assessments`. Candidate invitation capabilities are stored only
as SHA-256 lookup hashes; the raw token exists only in the invitation link.

## Timing the lists

`load_test_lists.py` fills a test database (its name must end in `_ci` or `_test`)
with 10,000 made-up candidates and the jobs, assessments and emails that go with
them, then prints how long each dashboard list takes through the API. `--explain`
adds the query plan of the slow ones.

```powershell
$env:DATABASE_URL = "postgresql://user:password@host/lists_test"
python database/load_test_lists.py
```

On 2026-12-22 every list answered in under 0.25 seconds, most of them in under
10 ms, with the indexes the schema already had, so none were added.
