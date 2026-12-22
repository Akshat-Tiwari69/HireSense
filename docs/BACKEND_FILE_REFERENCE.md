# Backend File Reference

What every backend Python file does and where its routes live. Line counts are
approximate (December 2026). Request and response details are in
[API.md](API.md); how a request moves through these modules is in
[BACKEND_FLOW_MAP.md](BACKEND_FLOW_MAP.md).

---

## File Overview

### Application and Routes

| File | Lines | Purpose |
|------|-------|---------|
| `app.py` | ~360 | Flask app setup: logging and error tracking, JWT config and revocation, blueprint registration, the background task runner and assessment sweep, error handlers, health routes |
| `run.py` | ~30 | Development server entry point (`python run.py`) |
| `websocket_server.py` | ~650 | Socket.IO server: authenticated WebRTC signalling routed per staff viewer, `get_ice_servers`, `video_state`; exposes `app_with_socketio` |
| `auth.py` | ~370 | Login, demo login, renewing a session, sign-out, current user, token verification, `issue_session()` |
| `password_routes.py` | ~130 | Forgot, reset and change password under `/api/auth` (#69) |
| `resume_routes.py` | ~350 | Public application upload (`POST /api/resume/upload`) with the consent record |
| `interviewer_routes.py` | ~1,150 | Hiring review API (interviewer, recruiter, sector admin): applications, scheduling, results, review, evidence, decisions |
| `job_routes.py` | ~1,400 | Sectors, job postings, candidate-job matching, the `super_admin` audit list |
| `proctor_routes.py` | ~680 | Proctor dashboard API: sessions, violations, evidence, verdicts, statistics |
| `admin_routes.py` | ~40 | Parent admin blueprint that registers the six admin sub-blueprints |
| `admin_users.py` | ~360 | Staff user CRUD |
| `admin_candidates.py` | ~420 | Candidate list/edit/delete, status reset, missing details |
| `admin_content.py` | ~920 | Bulk ZIP upload, AI enhance, question banks; each queues a background task |
| `admin_analytics.py` | ~140 | Analytics, database stats, email logs |
| `admin_audit.py` | ~170 | `GET /api/admin/audit-log`: the audit trail with filters and paging (#71) |
| `admin_privacy.py` | ~90 | A candidate's data summary, export and erase (#81) |
| `permissions.py` | ~150 | The permission matrix: `ROLE_PERMISSIONS`, `require_permission()`, `can()`, `sector_scope()` (#84) |
| `task_routes.py` | ~230 | `GET /api/tasks/<id>`, the admin task list and retry |
| `ops_routes.py` | ~120 | `GET /api/health/metrics` (loopback only) and `POST /api/client-errors` |
| `privacy_routes.py` | ~20 | `GET /api/privacy`: the notice version and retention periods |
| `webhook_routes.py` | ~140 | `POST /api/webhooks/resend`: signed delivery reports, saved in the email log |
| `sitemap_routes.py` | ~70 | `GET /api/sitemap.xml`: the public pages and open roles for search engines |
| `interviewee_routes.py` | ~30 | Parent candidate blueprint that registers the three sub-blueprints |
| `interviewee_session.py` | ~470 | Token verification, start/resume, remaining time |
| `interviewee_answers.py` | ~690 | Answer submission, code runs, completion and scoring |
| `interviewee_monitoring.py` | ~270 | Violation reports (with screenshot evidence) and time sync |

### Database Layer

| File | Lines | Purpose |
|------|-------|---------|
| `db_config.py` | ~310 | `ThreadedConnectionPool`, TLS and production role checks, statement timeout, `db_connection()` |
| `schema_version.py` | ~50 | `REQUIRED_SCHEMA_VERSION` (5) and `schema_readiness()`, which makes readiness fail while migrations are missing |
| `user_db.py` | ~100 | User queries and `user_auth_version()`; defines `DatabaseError` |
| `candidate_db.py` | ~540 | Applications: one row per person and job |
| `assessment_db.py` | ~2,060 | Assessments, answers, scoring, scheduling, token access |
| `proctoring_db.py` | ~220 | Violation recording and counts |
| `email_db.py` | ~140 | Email log reads and writes, and delivery reports |

### Background Work

| File | Lines | Purpose |
|------|-------|---------|
| `background_tasks.py` | ~760 | The task queue: `enqueue()`, `wake()`, a runner in the gunicorn worker that claims due tasks with `FOR UPDATE SKIP LOCKED`, retries, `retry_task()`, and the hourly retention sweep (#73) |
| `task_handlers.py` | ~490 | One handler per task kind: resume analysis, bulk upload and each file of it, question banks, assessment questions, matching, AI writing help |
| `resume_screening.py` | ~120 | Reads a resume and assesses it against one job, with local rules when AI fails |
| `document_text.py` | ~380 | Reads untrusted PDF and DOCX files in a short-lived child process with CPU, memory and time limits (`DOCUMENT_PARSE_*`) |
| `assessment_sweeper.py` | ~110 | Closes assessments whose candidate left mid-way (#59) |
| `data_retention.py` | ~150 | Deletes screenshots and resume files whose retention period passed, with one audit entry per batch (#81) |

Never start gunicorn with `--preload`: the runner and the sweep would start in
the arbiter instead of the worker.

### Assessments and Scoring

| File | Lines | Purpose |
|------|-------|---------|
| `assessment_questions.py` | ~160 | Builds one assessment's stored question set (below) |
| `questions_bank.py` | ~1,100 | The offline question bank (below) |
| `question_banks.py` | ~260 | Uploaded question banks: validation, links to jobs and sectors, sampling, statistics |
| `coding_problem_check.py` | ~85 | Runs an AI-written coding problem's reference solution on the code runner and keeps only the test cases it agrees with; the solution is never stored |
| `ai_provider.py` | ~360 | The only module that calls OpenAI. `ask_json()` sends one request shaped by a JSON schema; model, timeout and retries per task, on/off switch, monthly budget, usage and cost records |
| `ai_question_generator.py` | ~680 | Question generation and its checks, with the question bank as fallback |
| `mcq_answers.py` | ~100 | `resolve_correct_index()`: the one way to read an MCQ answer key, so an option whose text is "C" or "3" is never mistaken for a letter or position (#56) |
| `code_harness.py` | ~160 | Wraps candidate code, reads its JSON result line, and compares parsed values, so `[0, 1]` equals `[0,1]` and `None` equals `null` (#57) |
| `code_runner_config.py` | ~110 | `code_runner_enabled()`, `code_runner_endpoint()` (a Piston v2-compatible runner, see `deploy/runner`), and `code_runner_status()` for readiness |
| `code_runner_turns.py` | ~110 | One code-runner call at a time per candidate, so nobody can hold both runner slots |
| `assessment_review.py` | ~260 | Every answer of a finished assessment for its assigned reviewer (#65) |
| `session_integrity.py` | ~300 | The integrity summary reviewers see and the proctor's verdict (#66) |

### Proctoring, Privacy and Accounts

| File | Lines | Purpose |
|------|-------|---------|
| `proctoring_rooms.py` | ~190 | Who is connected to which live session, in memory or in Redis for several workers (#90) |
| `proctoring_ice.py` | ~370 | STUN and TURN servers for live video: `PROCTORING_TURN_PROVIDER` `none`, `shared-secret` (coturn) or `cloudflare`, with short-lived credentials; `relay_status()` for readiness (#74) |
| `audit_trail.py` | ~160 | `record()`: one `audit_log` row per privileged action, written with the change it describes; secrets never reach it (#71) |
| `candidate_privacy.py` | ~500 | Summary, export (ZIP) and erase of everything stored about one person (#81) |
| `privacy_settings.py` | ~70 | `PRIVACY_NOTICE_VERSION` and `RETENTION_EVIDENCE_DAYS` (default 90) and `RETENTION_RESUME_DAYS` (default 365) |
| `password_reset.py` | ~200 | Single-use reset links that expire after 30 minutes, and changing your own password (#69) |

### Services and Utilities

| File | Lines | Purpose |
|------|-------|---------|
| `resume_analyzer.py` | ~520 | AI resume analysis with a rule-based fallback; `analyze_resume()` always returns the same shape |
| `resume_name.py` | ~160 | The candidate's name from the top of a resume without AI, or none when nothing looks like one |
| `resume_parser.py` | ~90 | `job_skill_list()`, `read_resume_text()`, `parse_resume()`, `calculate_match_score()` |
| `job_matcher.py` | ~380 | Rule-based scoring plus AI re-ranking of the top 5 matches |
| `email_service.py` | ~840 | Email through Resend or SMTP (`EMAIL_PROVIDER` `auto`, `resend` or `smtp`): confirmations, invitations, reminders, cancellations, rejections, decisions, password resets |
| `email_templates.py` | ~65 | Renders `templates/email/*.html` and `.txt` with the organization's name and logo. Stored copies are compared in `tests/test_email_templates.py` |
| `assessment_reminders.py` | ~95 | Queues assessment reminders; the task itself is the record that one was made |
| `calendar_invite.py` | ~70 | The `assessment.ics` file attached to invitations; it never holds the assessment link |
| `frontend_url.py` | ~30 | The web app's public address (`FRONTEND_URL`) for emailed links |
| `storage_config.py` | ~110 | Private upload root and safe paths inside it |
| `demo_mode.py` | ~20 | `demo_mode_enabled()` and the demo account emails |
| `datetime_utils.py` | ~80 | `parse_client_datetime()` (rejects times without an offset) and `resolve_time_zone()` |
| `listing.py` | ~160 | Paging, search, filters and sorting of every list route: `ListSpec`, `parse_list_query()`, `page_ids()`, `list_response()` |
| `json_provider.py` | ~20 | JSON responses that write dates as ISO 8601 |
| `shared_state.py` | ~35 | The Redis client that several workers share (`REDIS_URL`) |
| `rate_limiter.py` | ~140 | Per-endpoint limits (Flask-Limiter). In memory, or in Redis when `REDIS_URL` is set |
| `security_headers.py` | ~160 | HTTP security headers, proxy headers, CORS origin validation |
| `request_logger.py` | ~120 | Request logging with timing; gives each request its `X-Request-ID` |
| `log_setup.py` | ~120 | JSON log lines in production (`LOG_FORMAT`), each with the request id; assessment tokens are removed |
| `error_tracking.py` | ~310 | Optional Sentry or GlitchTip (`SENTRY_DSN`) without personal data |
| `ops_metrics.py` | ~140 | The counts `GET /api/health/metrics` gives the on-host monitor |

### Scripts

| File | Purpose |
|------|---------|
| `scripts/run_migration.py` | `--schema` for an empty database, `--upgrade` to apply pending numbered migrations, `--status` to list them |
| `scripts/rescore_mcq_answers.py` | Re-grades saved MCQ answers with the canonical answer key (#56). A dry run by default; `--apply` writes the changes |
| `scripts/ai_eval.py` | Runs the AI features on the golden set in `scripts/ai_golden.json`, to check a new model or prompt; `--rules` checks the local rules instead |
| `scripts/check_coverage.py` | Fails CI when coverage of the grading and scoring modules, or of the backend as a whole, drops below its floor |
| `scripts/send_test_email.py` | Manual check that email delivery is configured |
| `scripts/_bootstrap.py` | Adds `backend/` to `sys.path` for the scripts |

---

## app.py

Creates the Flask app, loads `local.env` (if present) or `.env`, and configures:

- **Logging and errors:** `configure_logging()` and `init_error_tracking()` run
  first. Unexpected errors answer 500 with the request's `request_id`.
- **JWT:** `JWT_SECRET_KEY` (required, validated), HS256, header-only tokens,
  lifetime from `JWT_ACCESS_TOKEN_MINUTES` (default 60). `_is_staff_token_revoked()`
  rejects tokens whose session was signed out, or whose user was deleted, changed
  role, or was updated since login (a new password, for example). Every token
  problem answers 401 with a `code`; a database outage answers 503.
- **Middleware:** CORS, security headers, request logging, rate limiting.
- **Body limit:** 11 MB (`MAX_REQUEST_BODY_MB`), rejected early by `reject_oversized_request()`.
- **Startup checks:** invalid `DOCUMENT_PARSE_*`, retention or task settings stop
  the app from starting rather than failing requests later.
- **Background work:** `start_sweeper()` and `start_runner()` (see above).

### Blueprint Registration

```python
app.register_blueprint(auth_bp, url_prefix='/api/auth')
app.register_blueprint(password_bp, url_prefix='/api/auth')
app.register_blueprint(interviewer_bp, url_prefix='/api/interviewer')
app.register_blueprint(interviewee_bp, url_prefix='/api/interviewee')
app.register_blueprint(admin_bp, url_prefix='/api/admin')
app.register_blueprint(proctor_bp, url_prefix='/api/proctor')
app.register_blueprint(jobs_bp, url_prefix='/api/jobs')
app.register_blueprint(resume_bp, url_prefix='/api')
app.register_blueprint(tasks_bp, url_prefix='/api/tasks')
app.register_blueprint(admin_tasks_bp, url_prefix='/api/admin')
app.register_blueprint(ops_bp, url_prefix='/api')
app.register_blueprint(privacy_bp, url_prefix='/api')
```

### Routes

| Route | Method | Function | Description |
|-------|--------|----------|-------------|
| `/` | GET | `root()` | API info |
| `/api/health` | GET | `health_check()` | Liveness and `demo_mode` flag |
| `/api/health/ready` | GET | `readiness_check()` | PostgreSQL, `schema`, `code_runner` and `video_relay`; 503 rolls a deploy back |

---

## auth.py and password_routes.py

| Route | Method | Function | Auth |
|-------|--------|----------|------|
| `/api/auth/login` | POST | `login()` | No |
| `/api/auth/demo-login` | POST | `demo_login()` | No (only when `DEMO_MODE=true`) |
| `/api/auth/me` | GET | `get_current_user()` | JWT |
| `/api/auth/verify` | GET | `verify_token()` | JWT |
| `/api/auth/forgot-password` | POST | `forgot_password()` | No; same answer whether or not the account exists |
| `/api/auth/reset-password` | POST | `reset_password()` | No; the emailed token |
| `/api/auth/change-password` | POST | `change_password()` | JWT; answers with a new session |

Passwords are hashed with Werkzeug (`hash_password()`, `verify_password()`).
`login()` compares against a dummy hash for unknown emails so response time does
not reveal whether an account exists. There is no registration route; admins
create users through `admin_users.py`. A new password moves `users.updated_at`,
which ends every older session. Reset is off in demo mode, and the shared demo
accounts cannot change their passwords.

---

## resume_routes.py

| Route | Method | Function | Description |
|-------|--------|----------|-------------|
| `/api/resume/upload` | POST | `upload_resume()` | Validate and store a PDF/DOCX (max 10 MB), store the application and its consent record, and queue the resume analysis |

The email and the privacy notice version are required. The public response
contains only the application ID, its status, the analysis status (`pending`)
and the selected job; the analysis is visible to hiring staff only.

---

## interviewer_routes.py

All routes require a hiring-review role (`interviewer`, `recruiter`,
`sector_admin`) via `require_interviewer_role`, plus an assignment or sector
check.

| Route | Method | Function | Description |
|-------|--------|----------|-------------|
| `/candidates` | GET | `get_candidates()` | Applications the reviewer can see |
| `/candidates/<id>` | GET | `get_candidate_details()` | Application details |
| `/candidates/<id>/resume` | GET | `download_resume()` | Download the stored resume (410 after retention) |
| `/candidates/<id>/reject` | POST | `reject_candidate()` | Reject and send email |
| `/candidates/<id>/schedule` | POST | `schedule_assessment()` | Schedule, queue question generation, email the link |
| `/candidates/<id>/schedule/reschedule` | POST | `reschedule_assessment()` | New time and link for an unstarted or missed assessment |
| `/candidates/<id>/schedule/resend` | POST | `resend_assessment_invitation()` | New link for the same time |
| `/candidates/<id>/schedule/cancel` | POST | `cancel_assessment()` | Cancel an unstarted or missed assessment |
| `/assessments/<candidate_id>` | GET | `get_assessment_results()` | Latest finished assessment, with its `integrity` summary |
| `/assessments/<id>/review` | GET | `get_assessment_review()` | Every answer, the answer key and each test's result |
| `/violations/<id>/screenshot` | GET | `get_violation_screenshot()` | Evidence image for the assigned reviewer |
| `/assessments/<id>/final-decision` | POST | `make_final_decision()` | Record hire/no-hire and email the candidate |

Scheduling a technical assessment answers 503 while `code_runner_enabled()` is
false.

---

## interviewee_session.py, interviewee_answers.py, interviewee_monitoring.py

Registered under `/api/interviewee` by `interviewee_routes.py`. Every route
authenticates with the `X-Assessment-Token` header.

| Route | Method | Function | File |
|-------|--------|----------|------|
| `/assessment/verify` | GET | `verify_assessment_token()` | `interviewee_session.py` |
| `/assessment/start` | POST | `start_assessment_with_token()` | `interviewee_session.py` |
| `/assessment/<id>/remaining-time` | GET | `get_remaining_time()` | `interviewee_session.py` |
| `/assessment/<id>/submit-answer` | POST | `submit_answer()` | `interviewee_answers.py` |
| `/run-code` | POST | `run_code()` | `interviewee_answers.py` |
| `/assessment/<id>/complete` | POST | `complete_assessment()` | `interviewee_answers.py` |
| `/assessment/<id>/violation` | POST | `report_violation()` | `interviewee_monitoring.py` |
| `/assessment/<id>/sync-time` | POST | `sync_assessment_time()` | `interviewee_monitoring.py` |

Starting is allowed within ±30 minutes of the scheduled time, and a first start
records the rules version the candidate accepted. Scores are computed
server-side: MCQ answers through `mcq_answers.resolve_correct_index()`, coding by
running the stored test cases on the code runner (one call at a time per
candidate, compared by `code_harness`), and psychometric traits from the stored
scenarios.

---

## Admin sub-blueprints

Registered under `/api/admin` by `admin_routes.py`; each route names its
permission with `@require_permission` (see [ROLES.md](ROLES.md#permission-matrix)).

| File | Routes |
|------|--------|
| `admin_users.py` | `GET/POST /users`, `PUT/DELETE /users/<id>` (privileged accounts need `super_admin`) |
| `admin_candidates.py` | `GET /candidates`, `PUT/DELETE /candidates/<id>`, `POST /reset-candidate-status/<id>`, `GET /absence-of-details` |
| `admin_content.py` | `POST /bulk-upload`, `POST /ai-enhance`, `POST /question-bank/upload` (each answers 202 with a task), `GET /question-bank`, `GET/PUT/DELETE /question-bank/<id>`, `PATCH /question-bank/<id>/toggle` |
| `admin_analytics.py` | `GET /analytics`, `GET /db/stats`, `GET /email-logs` |
| `admin_audit.py` | `GET /audit-log` |
| `admin_privacy.py` | `GET /candidates/<id>/privacy`, `GET /candidates/<id>/export`, `POST /candidates/<id>/erase` |

`task_routes.py` adds `GET /tasks` and `POST /tasks/<id>/retry` under the same
prefix (its own blueprint, `admin_tasks_bp`).

---

## job_routes.py and proctor_routes.py

See [API.md](API.md) for the full route lists. Recruiters and sector admins
only see their own sector's jobs and people. `POST /match-candidate` queues a
`candidate_match` task. `proctor_routes.py` restricts every route to the
`proctor` role and to assessments assigned to the proctor or still unassigned;
`PUT /assessments/<id>/verdict` records the session verdict through
`session_integrity.record_verdict()`.

---

## questions_bank.py

The one offline question bank, and the starter-code helpers the code harness uses.

- `TECHNICAL_MCQS` (45) and `GENERAL_MCQS` (43): four-option questions with the answer stored as option text, grouped by category.
- `PSYCHOMETRIC_SCENARIOS` (18): role-neutral workplace scenarios with an `optimal_choice` index and a trait.
- `CODING_PROBLEMS` (8): easy, medium and hard problems with Python and JavaScript starter code and visible and hidden test cases.

| Function | Returns | Description |
|----------|---------|-------------|
| `sample_mcqs(count, technical=..., rng=None, exclude=())` | `list` | Questions from one track, one per category before any repeats, numbered from 1 |
| `sample_psychometric_scenarios(count, rng=None, exclude=())` | `list` | Scenarios with different traits, numbered from 1 |
| `pick_coding_problem(difficulty, rng=None)` | `dict` | A copy of a random problem of that difficulty (medium if unknown) |
| `shuffle_mcq_options(questions, rng=None)` | `list` | Options in a new order per question, with `correct_index` and `correct_answer` moved to match |
| `shuffle_scenario_options(scenarios, rng=None)` | `list` | Options in a new order, with `optimal_choice` moved to match |
| `normalize_starter_code(starter_code)` / `get_starter_function_name(code, language)` | | Canonical starter code and the function the harness calls |

Randomness comes from `random.SystemRandom` and is never seeded. Tests pass their own `rng`.

## assessment_settings.py

The settings each job can change: time limit, question counts and difficulty,
score weights, recommendation thresholds and proctoring. `validate_settings`
checks a request, `stored_settings` completes a stored value (NULL means the
defaults), and `technical_score`, `overall_score` and `recommendation` are the
only place scores are combined. A job's settings are copied to the schedule and
from there to the assessment, so later edits change neither.

---

## assessment_questions.py

`generate_assessment_questions(candidate_skills, job_skills, job_title, is_technical_role, settings=None, job_id=None)`
builds the stored question set for one assessment: the MCQs and psychometric
scenarios its settings ask for (10 and 3 by default) and, for technical roles,
one coding problem. The job's question banks supply their share of the MCQs
first (`question_banks.sample_questions`). It runs the AI
generator's three parts concurrently; each part falls back to the bank on its
own, and short results are filled from the bank. The MCQ and scenario options
are then shuffled once for this assessment. Scheduling queues an
`assessment_questions` task that stores the set on the schedule; a candidate
who starts before it finishes gets a set from the bank. Starting copies the set,
so the order never changes after a candidate has seen it.

---

## scripts/run_migration.py

```bash
# Fresh, empty PostgreSQL database
python scripts/run_migration.py --schema

# Any installed database: apply the numbered migrations it has not run yet
python scripts/run_migration.py --upgrade

# List applied and pending migrations without changing anything
python scripts/run_migration.py --status
```

Migrations live in `database/migrations` (`0001_baseline.sql` to
`0011_fair_screening.sql`). Each runs once, in order, and is recorded with
its checksum in `schema_migrations`. A database installed before migrations
were tracked is refused.
The script reads `DATABASE_URL`, serializes concurrent schema work with a
PostgreSQL advisory lock, and does not create accounts or embed passwords. In
production the deploy never migrates: an admin runs `sudo hiresense-db-upgrade <sha>`
(see [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)), and readiness reports
`schema: "behind"` until then.

---

## Database Domain Modules

### user_db.py

Authentication and user lookup. All other modules import `DatabaseError` from here.

| Function | Returns | Description |
|----------|---------|-------------|
| `create_user(email, password_hash, role, name)` | `int` | Insert user, return new user ID |
| `get_user_by_email(email)` | `dict \| None` | Lookup by email |
| `get_user_by_id(user_id)` | `dict \| None` | Lookup by ID |
| `user_auth_version(user)` | `str \| None` | The value staff JWTs carry (the account's `updated_at`), so any change to the account revokes older tokens |

### candidate_db.py

Applications. Since #68 a row is one application: a person (by email) and the
job they applied to (`applied_job_id`). `best_match_job_id` is only a
suggestion.

| Function | Returns | Description |
|----------|---------|-------------|
| `get_application_for_job(email, job_id)` | `dict \| None` | The person's existing application for this job |
| `insert_pending_application(name, email, phone, resume_path, job_id, *, on_created=None)` | `int` | Store an application whose resume is not analysed yet; `on_created` queues work in the same transaction |
| `insert_candidate_application(...)` | `int` | Store an analysed application and its match in one transaction (bulk uploads) |
| `record_application_analysis(candidate_id, parsed_data, ai_reasoning, pros, cons, *, fill_name)` | | Save a finished analysis on its application and match |
| `find_application_by_resume(resume_path)` | `dict \| None` | The application stored with a resume file |
| `analysis_state(task_status, task_error)` | `tuple` | `(analysis_status, analysis_error)` for the dashboard |
| `get_candidate_by_id(candidate_id)` | `dict \| None` | One application with parsed skills |
| `list_interviewer_candidates(interviewer_id, query, sector_id=None)` | `(rows, total, summary)` | One page of the applications a reviewer can see, with the person's other applications, and counts over all of them |
| `shortlist_for_score(score)` | `str` | Bucket a 0-100 match score |

### assessment_db.py

Assessment lifecycle, answers, scoring, scheduling, and token access.

**Core assessment:**

| Function | Returns | Description |
|----------|---------|-------------|
| `get_assessment_by_id(assessment_id)` | `dict \| None` | Fetch assessment record |
| `get_latest_completed_assessment_by_candidate_id(candidate_id)` | `dict \| None` | Latest finished assessment of an application |
| `finalize_assessment(assessment_id)` | `dict` | Score and complete an assessment as one serialized transaction; idempotent |
| `record_final_decision(assessment_id, decision, rationale, actor_id)` | `dict \| None` | Store the human outcome separately from automated recommendations, and audit it |
| `find_overdue_assessment_ids(grace_seconds, limit)` | `list` | Active assessments whose time limit passed (the sweep) |
| `void_unanswered_assessment(assessment_id)` | | Undo an abandoned start that never received its questions |

**Answers:**

| Function | Returns | Description |
|----------|---------|-------------|
| `save_mcq_response(assessment_id, question_id, selected_answer, is_correct, time_spent)` | | Upsert MCQ answer |
| `get_saved_mcq_answers(assessment_id)` | `dict` | `{question_id: selected_answer}` |
| `save_coding_submission(assessment_id, problem_id, language, code, test_cases_passed, total_test_cases, test_results, scoring_seconds)` | | Save a scored solution with each case's result |
| `get_saved_coding_submission(assessment_id)` | `dict \| None` | Latest coding submission |
| `save_code_draft(assessment_id, problem_id, language, code)` | `None` | Keep unsaved code (#106); never scored |
| `get_code_drafts(assessment_id)` | `list[dict]` | Drafts newer than the saved solution |
| `trusted_test_results(document, code, tests_passed, total_tests)` | `list \| None` | Per-case results, only when they match the stored code and counts |
| `save_psychometric_response(assessment_id, question_id, trait, score, scenario_response)` | | Upsert psychometric response |
| `get_saved_psychometric_answers(assessment_id)` | `dict` | `{question_id: selected_option_index}` |

**Scoring:**

| Function | Returns | Description |
|----------|---------|-------------|
| `section_scores(**counts)` | `dict` | MCQ and coding scores over what was assigned (unanswered counts as zero), with answered and test counts; the one rule used by `finalize_assessment` and every staff view |
| `section_scores_for_display(row)` | `dict` | `section_scores` for a row that selected `SECTION_COUNT_COLUMNS`, rounded to two places |

**Scheduling:**

| Function | Returns | Description |
|----------|---------|-------------|
| `create_scheduled_assessment(candidate_id, interviewer_id, scheduled_time, is_technical_role, ..., access_token, on_created)` | `int` | Schedule an assessment with its token and move the application to under review |
| `reissue_assessment_invitation(candidate_id, interviewer_id, access_token, scheduled_time, ip_address)` | | New link, and optionally a new time, for an unstarted schedule |
| `cancel_scheduled_assessment(candidate_id, interviewer_id, ip_address)` | | Cancel an unstarted assessment |
| `cancel_schedule_after_invitation_failure(schedule_id, interviewer_id)` | `bool` | Undo a schedule whose invitation could not be sent |
| `reject_scheduled_candidate(candidate_id, interviewer_id)` | | Cancel a pre-start schedule and reject in one transaction |
| `store_prepared_questions(schedule_id, questions_data)` | `bool` | Give a schedule its question set unless it already has one or has started |

**Token access:**

| Function | Returns | Description |
|----------|---------|-------------|
| `generate_assessment_token()` | `str` | Secure random URL-safe token; only its hash is stored (`hash_assessment_token()`) |
| `get_assessment_by_token(token)` | `dict \| None` | Fetch assessment and candidate info by token |
| `start_assessment_by_token(token, rules_version=None)` | `dict \| None` | Create or resume the one assessment for a schedule. A new one needs the rules version the candidate accepted, recorded in `audit_log` in the same transaction |
| `verify_assessment_access_token(token, assessment_id, ...)` | `bool` | Whether a token may reach an assessment in its current state |

**Questions and time:**

| Function | Returns | Description |
|----------|---------|-------------|
| `save_assessment_questions(assessment_id, questions_data)` | | Store the question set |
| `get_assessment_questions(assessment_id)` | `dict \| None` | Retrieve stored questions |
| `update_assessment_time_elapsed(assessment_id, time_elapsed_seconds)` | | Update elapsed time |
| `get_assessment_time_elapsed(assessment_id)` | `int` | Seconds elapsed since `started_at` |

### proctoring_db.py

| Function | Returns | Description |
|----------|---------|-------------|
| `record_proctoring_violation(assessment_id, violation_type, description, severity, screenshot_path)` | `int` | Record a violation with an optional private evidence path |
| `record_proctoring_violation_with_count(...)` | `tuple` | The same, returning `(id, count)` atomically |
| `get_violations_for_assessment(assessment_id)` | `list[dict]` | All violations, newest first |
| `count_violations_for_assessment(assessment_id)` | `int` | Total violation count |

### email_db.py

Email log persistence (used by `email_service.py`).

| Function | Returns | Description |
|----------|---------|-------------|
| `log_email(recipient_email, recipient_name, email_type, subject, status, error_message)` | `int` | Insert email log entry, return ID |
| `get_candidate_emails(candidate_email)` | `list[dict]` | All emails sent to a candidate, newest first |

---

## Related Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) - System architecture
- [BACKEND_FLOW_MAP.md](BACKEND_FLOW_MAP.md) - How requests move through the modules
- [API.md](API.md) - API reference
- [DATABASE.md](DATABASE.md) - Database structure and migrations

---

*Last Updated: December 2026*
