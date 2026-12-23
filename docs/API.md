# API reference

This document provides a complete reference for the HireSense
REST API and WebSocket events.

## Conventions

**Base URL:** `http://localhost:5000` in development. In production the API
shares the site's origin (`https://hiresense.tiwaribabu.in/api/...`), because
Caddy forwards `/api/*` and `/socket.io/*` to the backend.

All responses follow a standard envelope:

```json
{
  "status": "success",
  "message": "Description",
  "data": { }
}
```

**Authentication:** Protected endpoints require a JWT token in the
`Authorization` header:

```
Authorization: Bearer <access_token>
```

Tokens expire after `JWT_ACCESS_TOKEN_MINUTES` (default 60 minutes).
[`POST /api/auth/refresh`](#sessions) exchanges a valid token for a new one until
`STAFF_SESSION_MAX_HOURS` (default 12) after signing in. A token is also rejected
once its session was signed out, or the user's account is updated or deleted (a
new password or role, for example). Obtain a token via the login endpoint.

A token problem always answers 401 with
`{"status": "error", "code": "...", "message": "..."}`, where `code` is
`token_missing`, `token_invalid`, `token_expired` or `session_ended`.

**Request ids:** every response carries an `X-Request-ID` header. An unexpected
failure answers 500 with `{"status": "error", "message": "Internal server error",
"request_id": "..."}`; the same id is on the server's log lines and on the
error-tracking event, so quote it when reporting a problem.

**Rate limits:** limited routes answer 429 when called too often. The limits
are listed in [ARCHITECTURE.md](ARCHITECTURE.md#rate-limiting).

**Lists:** every route described as a *paged list* answers one page:

```json
{"status": "success", "data": [], "total": 134, "page": 2, "page_size": 25, "next_cursor": 3}
```

`next_cursor` is the `page` to ask for next, or `null` on the last one. All of
them take `page`, `page_size` (default 25, at most 100), `q` (a search of at most
200 characters), `sort` and `order` (`asc` or `desc`). Each route names its sorts,
default first, and its filters, where `all` or nothing means no filter. A value a
list cannot use answers 400. Search and filters never reach past what the caller
may see.

**Background tasks:** slow work (AI matching and writing help, bulk uploads,
question bank parsing) answers `202 Accepted` with
`data.task.{id, kind, state}`. Poll [`GET /api/tasks/:task_id`](#background-tasks)
until `state` is `succeeded` (read `result`) or `failed` (read `message`).

## Roles

Each staff endpoint needs one permission, and 403 means the caller's role does
not hold it. [ROLES.md](ROLES.md#permission-matrix) lists the roles and what
each one may do. `sector_admin` and `recruiter` accounts only reach records in
their own sector.

---

## Authentication

**Prefix:** `/api/auth`

### Login

```
POST /api/auth/login
```

Authenticate and receive a JWT token.

| Field | Type | Required |
|-------|------|----------|
| `email` | string | Yes |
| `password` | string | Yes |

**Response:** `data.access_token`, `data.user.{id, email, role, name}`

There is no public registration endpoint. Admins create staff accounts with
`POST /api/admin/users`.

### Demo login

```
POST /api/auth/demo-login
```

Signs in as a seeded demo account. Only exists when `DEMO_MODE=true`
(otherwise 404).

| Field | Type | Required |
|-------|------|----------|
| `role` | string | Yes; `admin`, `interviewer`, `proctor`, or `recruiter` |

**Response:** same as login. The demo recruiter works in one sector.

### Get current user

```
GET /api/auth/me
```

Returns the authenticated user's profile. Requires JWT.

**Response:** `data.{id, email, role, name, sector_id, created_at}`

### Verify token

```
GET /api/auth/verify
```

Validate that the current JWT token is still valid. Requires JWT.

**Response:** `data.{user_id, role, name, expires_in, session_ends_in}`, with
the seconds left on the token and on the session.

### Sessions

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/api/auth/refresh` | JWT | A new token for the same session. Answers like login: `data.{access_token, expires_in, session_ends_in, user}` |
| `POST` | `/api/auth/logout` | JWT | Ends the session on the server; every token it was given stops working |

The tokens travel only in the `Authorization` header, never in a cookie, so
another site cannot use them.

### Passwords

New passwords must be 8 to 128 characters.

| Method | Path | Auth | Body | Description |
|--------|------|------|------|-------------|
| `POST` | `/api/auth/forgot-password` | Public | `email` | Emails a reset link that works for 30 minutes and only once. The answer is the same whether or not a staff account uses the address |
| `POST` | `/api/auth/reset-password` | Public | `token`, `password` | Sets a new password from the link's token. Every session of the account ends |
| `POST` | `/api/auth/change-password` | JWT | `current_password`, `new_password` | Changes your own password. Answers with a new session (`data.access_token`, `data.user`), while every other session ends |

A wrong current password or an invalid or expired link answers 400, never 401,
so the session that asked stays signed in. In demo mode the forgot and reset
routes answer 403 (the demo sends no email), and the shared demo accounts
cannot change their password (403). Reset links need an email provider and
`FRONTEND_URL`.

---

## Admin endpoints

**Prefix:** `/api/admin` — Requires `admin` or `super_admin`. Creating, editing, or deleting `admin`/`super_admin` accounts requires `super_admin`.

### User management

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/admin/users` | Paged list of staff. `q`: name, email. `sort`: `created_at` (oldest first), `name`, `email`, `role`. Filter: `role` |
| `POST` | `/api/admin/users` | Create a user (`name`, `email`, `password`, `role`) |
| `PUT` | `/api/admin/users/:user_id` | Update user fields |
| `DELETE` | `/api/admin/users/:user_id` | Delete a user |

### Candidate management

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/admin/candidates` | Paged list of applications with scores and status. `q`: name, email, role. `sort`: `created_at`, `name`, `match_score`. Filters: `status`, `job_id` |
| `GET` | `/api/admin/absence-of-details` | Paged list of candidates missing key information, with the same `q` and `sort`. Filter: `job_id` |
| `PUT` | `/api/admin/candidates/:candidate_id` | Update candidate fields |
| `DELETE` | `/api/admin/candidates/:candidate_id` | Delete candidate and related data |
| `POST` | `/api/admin/reset-candidate-status/:candidate_id` | Reset status to "Applied" |

Each candidates row is one application: a person (found by email) who applies
to two jobs has two rows, one per job.

### Candidate data requests

These cover every application from the candidate's email address. Both the
export and the erase are written to the audit trail.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/admin/candidates/:candidate_id/privacy` | What an export or erase covers: `email`, `applications[]` (`id`, `job_title`, `status`, `created_at`, `has_resume`), counts of `assessments`, `screenshots` and `emails`, and the `consent` records (`notice_version`, `recorded_at`) |
| `GET` | `/api/admin/candidates/:candidate_id/export` | A ZIP (`Cache-Control: no-store`) with `data.json` (applications, screening results, assessments with answers and scores, integrity events, proctor verdicts, schedules, emails sent, consent records, history), the resume files and the screenshots. Question content and hidden test cases are left out |
| `POST` | `/api/admin/candidates/:candidate_id/erase` | Body `{"confirm_email": "<the candidate's email>"}` (400 when it does not match). Deletes the applications and everything under them, the email log rows and the files; answers with what went (`application_ids`, `assessments`, `resume_files`, `screenshots`, `email_logs`, ...) |

The audit trail stays after an erase, without names, emails or phone numbers.

### Analytics and logs

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/admin/db/stats` | Aggregate database statistics |
| `GET` | `/api/admin/analytics` | System-wide analytics (candidates, assessments, scores) |
| `GET` | `/api/admin/email-logs` | Paged list of the emails sent. `q`: recipient, subject. `sort`: `sent_at`, `recipient`, `status`. Filter: `status` (`sent`, or `failed` for everything not delivered) |

### Audit trail

```
GET /api/admin/audit-log
```

Privileged actions, newest first. Read-only: no route changes the trail.

| Query | Description |
|-------|-------------|
| `actor` | Part of the acting user's email |
| `action`, `entity_type`, `entity_id` | Exact matches |
| `since`, `until` | ISO 8601 datetimes with a UTC offset |
| `limit` | 1 to 200, default 50 |
| `before` | An entry id: pass the previous page's `next_before` |

**Response:** `data.entries[]` (`id`, `created_at`, `user_id`, `user_email`,
`action`, `entity_type`, `entity_id`, `details`, `ip_address`, `user_agent`),
`data.next_before` (null on the last page), and the known `data.actions` and
`data.entity_types` for filter menus. With `DEMO_MODE=true`, IP addresses, browsers
and the emails of anyone but the demo's own accounts read "Hidden in the demo".

### Background tasks (admin)

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/admin/tasks` | Recent tasks, newest first, with `counts` per state. Query: `state` (`queued`, `running`, `succeeded`, `failed`, `cancelled`, or `active` for queued and running), `kind`, `limit` (1 to 100, default 50), `before` (an id, for the next page) |
| `POST` | `/api/admin/tasks/:task_id/retry` | Queue a failed or cancelled task again with fresh attempts; 409 when it has not failed or retrying cannot help |

Task kinds: `text_enhance`, `candidate_match`, `question_bank`,
`assessment_questions`, `resume_analysis`, `bulk_upload` and `resume_import`
(one per file of a bulk upload).

### Bulk upload

```
POST /api/admin/bulk-upload
```

Upload a ZIP archive (up to 100 PDF/DOCX resumes, 10 MB each) as
`multipart/form-data`. Processes the files concurrently against a job posting.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `file` | file | Yes | ZIP archive |
| `job_id` | string | Yes | Target job posting ID |

**Response:** `202` with `data.task` (kind `bulk_upload`) and
`data.summary.{total, job}`. Each file is screened by its own `resume_import`
task. `GET /api/tasks/:task_id` on the upload's task adds `progress`
(`total`, `done`, `finished`, `queued`, `running`, `success`, `duplicates`,
`errors`) and `items[]`, one per file with its result.

### AI enhancement

```
POST /api/admin/ai-enhance
```

Use AI to polish job or sector descriptions.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `type` | string | Yes | `job` or `sector` |
| `title` | string | Yes | Title to enhance |
| `description` | string | Yes | Description to enhance |

**Response:** `202` with `data.task` (kind `text_enhance`). The task's
`result` holds `enhanced_title` and `enhanced_description`, plus
`required_skills` and `preferred_skills` for a job. Answers 503 when
`OPENAI_API_KEY` is not set.

### Question bank

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/api/admin/question-bank/upload` | `admin` | Upload question bank (PDF/DOCX) |
| `GET` | `/api/admin/question-bank` | `admin` | Paged list of question banks. `q`: file, description, tags. `sort`: `created_at`, `filename`. Filter: `status` (`active`, `inactive`) |
| `GET` | `/api/admin/question-bank/:qb_id` | `admin` | Get question bank with parsed questions, what each still needs, and its statistics |
| `PUT` | `/api/admin/question-bank/:qb_id` | `admin` | Save the reviewed questions, the jobs and sectors, and whether the bank is active |
| `DELETE` | `/api/admin/question-bank/:qb_id` | `admin` | Delete question bank |
| `PATCH` | `/api/admin/question-bank/:qb_id/toggle` | `admin` | Toggle active/inactive status |

The upload answers `202` with `data.task` (kind `question_bank`). The task's
`result` holds the stored bank: `id`, `filename`, `questions_count`, the first
three `parsed_questions` and `raw_text_length`. A new bank is inactive.

`PUT` accepts any of these; what the request leaves out keeps its value:

| Field | Type |
|-------|------|
| `questions` | Up to 200 objects: `question`, `options`, `correct_answer` (an option's text), `category`, `difficulty` |
| `job_ids`, `sector_ids` | The jobs and sectors whose new assessments use the bank |
| `is_active` | `true` needs every question to have four different options and an answer (`400` otherwise; toggling answers `409`) |

Each question from `GET` has `correct_index`, `problem` (what it still needs, or
null) and `statistics` (`served`, `answered`, `correct_percent`,
`average_seconds`, or null before its first use). Changing a question's text,
options or answer starts its statistics again.

---

## Interviewer endpoints

**Prefix:** `/api/interviewer` — Requires `interviewer`, `recruiter`, or `sector_admin`. Interviewers only reach candidates assigned to them; recruiters and sector admins only reach their sector.

### Candidate operations

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/interviewer/candidates` | Paged list of applications. `q`: name, email, role. `sort`: `date`, `name`, `match_score`. Filters: `status` (the one shown, such as `scheduled` or `expired`), `score` (`high` 85+, `medium` 70 to 84, `low`), `job_id`. `summary` counts everyone the caller sees: `total`, `high_match`, `scheduled`, `completed`, `hired` |
| `GET` | `/api/interviewer/candidates/:candidate_id` | Application detail with assessment data |
| `GET` | `/api/interviewer/candidates/:candidate_id/resume` | Download resume file; 410 once the retention policy deleted it |
| `POST` | `/api/interviewer/candidates/:candidate_id/reject` | Reject candidate and send email notification |

Each row is one application, so a person who applied to two jobs appears twice,
once per job.

### Assessment scheduling

```
POST /api/interviewer/candidates/:candidate_id/schedule
```

Schedule an assessment and email the invitation. The AI-tailored questions are
written by a background task (`assessment_questions`) queued with the
schedule; a candidate who starts before it finishes gets a set from the
offline question bank instead.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `scheduled_time` | string | Yes | ISO 8601 datetime |
| `is_technical_role` | boolean | No | Default `true`. Disables coding section when `false`. The job's `coding` setting decides instead when it is `always` or `never`. A technical assessment answers 503 while the code runner is disabled |
| `job_id` | number | No | Defaults to the application's own job. Only an older application without a job may name another open job it was matched to |
| `additional_info` | string | No | Extra context for AI question generation |
| `time_zone` | string | No | The interviewer's IANA time zone, such as `Europe/London`. The invitation shows the time in it and in UTC. Default: `DEFAULT_TIME_ZONE`, else `Asia/Kolkata` |

**Response:** `201` with `data.{scheduled_assessment_id, job_id, scheduled_time, assessment_link, email_sent}`,
with `scheduled_time` in ISO 8601 UTC.

`scheduled_time` must include a UTC offset, such as `2026-12-15T05:00:00.000Z`
(what `Date.toISOString()` sends). A time without an offset is rejected, since
it could mean any time zone.

The invitation email names the role, the time with its zone, the start window,
the time limit and the sections, and attaches `assessment.ics`. The calendar
file never contains the assessment link.

| Method | Path | Body | Description |
|--------|------|------|-------------|
| `POST` | `/api/interviewer/candidates/:candidate_id/schedule/reschedule` | `scheduled_time`, optional `time_zone` | Move an unstarted or missed assessment; emails a new link |
| `POST` | `/api/interviewer/candidates/:candidate_id/schedule/resend` | optional `time_zone`, `email` | Email a new link for the same time; the old link stops working. `email` corrects the candidate's address first |
| `POST` | `/api/interviewer/candidates/:candidate_id/schedule/cancel` | none | Cancel an unstarted or missed assessment |

All API dates and times are ISO 8601 with their offset.

A candidate whose latest invitation bounced or was refused has the reason in
`invitation_problem` (`GET /api/interviewer/candidates`), else `null`.

### Assessment results

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/interviewer/assessments/:candidate_id` | Scores and details of the latest finished assessment, with `integrity` |
| `GET` | `/api/interviewer/assessments/:assessment_id/review` | Every answer of a finished assessment (409 while the candidate is still taking it) |
| `GET` | `/api/interviewer/violations/:violation_id/screenshot` | The image kept with an integrity event, for the assessment's assigned reviewer (404 otherwise) |

`integrity` summarizes what was flagged during the session: `events_total`,
`by_severity`, `highest_severity`, `by_type`, `screenshots`, an `events[]`
timeline in time order (at most 200 events, keeping the most severe; each has
a `screenshot_url` when an image was kept), `proctor_assigned`, and the
proctor's `verdict` (`verdict`, `notes`, `proctor_name`, `recorded_at`, or
null). It never changes a score.

The review holds the section scores, each multiple-choice question with the
candidate's answer and the correct one (`mcq`), each scenario with the
candidate's choice and the best response (`psychometric`), and the submitted
code with each test's result, hidden tests included (`coding`). Per-test
results are shown only when the stored code and counts match what was scored.
Only the reviewer assigned to the assessment may read it, never a candidate.

### Final decision

```
POST /api/interviewer/assessments/:assessment_id/final-decision
```

Record a hire or no-hire decision with optional rationale. Emails the decision
and `next_steps` to the candidate; the rationale stays with staff.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `decision` | string | Yes | `hire` or `no-hire` |
| `rationale` | string | No | Reasoning for the decision, for staff only |
| `next_steps` | string | No | Next steps communicated to candidate |

---

## Candidate (interviewee) endpoints

**Prefix:** `/api/interviewee` — Token-based access (no JWT required)

### Assessment access

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/interviewee/assessment/verify` | Verify the `X-Assessment-Token` header and describe the lobby: start window, duration, sections and the current `rules_version`. Opening the link never starts the timer; a first start sends `{"rules_version": "..."}` once the candidate accepts the rules, and a resume sends no body |
| `POST` | `/api/interviewee/assessment/start` | Start or resume using the `X-Assessment-Token` header |
| `GET` | `/api/interviewee/assessment/:assessment_id/remaining-time` | Server-calculated remaining time |

The assessment can only be started within ±30 minutes of its scheduled time.
All candidate endpoints authenticate with the `X-Assessment-Token` header.

### Answer submission

```
POST /api/interviewee/assessment/:assessment_id/submit-answer
```

Submit an answer during an active assessment. The `type` field determines
the expected payload:

**MCQ:**

| Field | Type |
|-------|------|
| `type` | `"mcq"` |
| `questionId` | number |
| `answer` | `"A"`, `"B"`, `"C"`, or `"D"` |
| `timeSpent` | number (seconds) |

**Coding:**

| Field | Type |
|-------|------|
| `type` | `"coding"` |
| `questionId` | number |
| `code` | string (max 100 KB) |
| `language` | `"python"` or `"javascript"` |

The server runs the stored test cases itself; client-reported results are ignored.

**Psychometric:**

| Field | Type |
|-------|------|
| `type` | `"psychometric"` |
| `questionId` | number |
| `selectedOption` | number (option index) |

The trait and score are looked up server-side from the stored scenario.

### Coding draft

```
PUT /api/interviewee/assessment/:assessment_id/code-draft
```

Keeps code the candidate has typed but not saved, one draft per language. It is
never scored, and finishing the assessment removes it. The page sends it every 45
seconds while it changes and when the page is left.

| Field | Type |
|-------|------|
| `problem_id` | number |
| `language` | `"python"` or `"javascript"` |
| `code` | string (max 100,000 characters, may be empty) |

Resuming returns `code_drafts`, newest first: `problem_id`, `language`, `code` and
`age_seconds`. Drafts older than the saved solution are left out.

### Run code

```
POST /api/interviewee/run-code
```

Run code against one stored test case. Returns 503 when the code runner is
disabled.

| Field | Type |
|-------|------|
| `language` | `"python"` or `"javascript"` |
| `code` | string (max 100 KB) |
| `problem_id` | number |
| `test_case_index` | number |

### Assessment completion

```
POST /api/interviewee/assessment/:assessment_id/complete
```

Finalize the assessment and calculate scores.

**Response:** `data.scores.{mcq, coding, technical, psychometric, overall}`,
`data.decision`, `data.ai_recommendation`

### Proctoring events

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/interviewee/assessment/:assessment_id/violation` | Report a proctoring violation (with optional base64 screenshot) |
| `POST` | `/api/interviewee/assessment/:assessment_id/sync-time` | Sync elapsed time |

The browser reports `violation_type` as one of:

| Type | When | Severity |
|------|------|----------|
| `tab_hidden` | The assessment tab was hidden | medium, with a screenshot |
| `focus_lost` | Another window or app took focus while the tab stayed visible | low |
| `copy_paste` | Text was copied, cut or pasted (only the length, never the text) | low; a paste of text not copied on the page is medium |
| `no_face` | No face in the camera for about 5 seconds | high, with a screenshot |
| `multiple_faces` | More than one face for about 3 seconds | high, with a screenshot |
| `face_detection_unavailable` | The browser cannot run the face checks; the camera is still shared | low |
| `camera_interrupted` | The camera stopped | high |

The backend accepts any short lowercase type name. Screenshot evidence is rate
limited per assessment. A video connection that fails is a network problem, so
it is logged (`video_state`, below) and never recorded as a violation.

---

## Proctor endpoints

**Prefix:** `/api/proctor` — Requires `proctor`. Results are limited to assessments assigned to the current proctor or still unassigned.

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/proctor/scheduled-assessments` | Paged list of the assessments of the next `days` (default 7) available to the current proctor. `q`: candidate, email, role. `sort`: `scheduled_time` (soonest first), `name` |
| `GET` | `/api/proctor/active-assessments` | Paged list of assigned or unassigned in-progress assessments with violation counts. The same `q`; `sort`: `started_at` (oldest first), `name` |
| `GET` | `/api/proctor/completed-assessments` | Paged list of the current proctor's completed assessments of the last `days` (default 7) with scores. The same `q`; `sort`: `completed_at`, `name` |
| `GET` | `/api/proctor/assessments/:assessment_id/violations` | Get all violations for an assessment, with `rules_acceptance`, `assessment_status`, `decision_recorded` and the current `verdict` |
| `PUT` | `/api/proctor/assessments/:assessment_id/verdict` | Record the session verdict (below) |
| `GET` | `/api/proctor/dashboard-stats` | Dashboard statistics scoped to the current proctor. `time_zone`: the IANA zone whose midnight starts today |
| `GET` | `/api/proctor/violations/:violation_id/screenshot` | Retrieve authorized violation evidence |
| `GET` | `/api/proctor/violations/flagged` | Paged list of flagged violations. The same `q`; `sort`: `severity`, `timestamp` |
| `GET` | `/api/proctor/violation-statistics` | Violation counts by type and severity over a period (`days`, default 30) |
| `GET` | `/api/proctor/anomaly-detection` | Assessments whose violation counts or scores look unusual |
| `GET` | `/api/proctor/quality-metrics` | Proctoring quality metrics |
| `GET` | `/api/proctor/job-performance` | Scores and violation totals per job posting |
| `GET` | `/api/proctor/shift-summary` | Today's assessments, scores, and violation totals for the current proctor. `time_zone` as above |
| `POST` | `/api/proctor/assign-assessment` | Claim an available assessment |

### Session verdict

```
PUT /api/proctor/assessments/:assessment_id/verdict
```

The proctor's verdict on a finished session, shown to the hiring reviewer
beside the recommendation. Only the assigned proctor may record it, after the
session ends (409 before) and until the hiring decision is recorded (409
after). Every change is written to the audit trail.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `verdict` | string | Yes | `clear`, `review_needed`, or `integrity_concern` |
| `notes` | string | Unless `clear` | What the reviewer should look at; at most 2,000 characters |

**Response:** `data` (the stored verdict) and `changed` (false when it was
already the same).

---

## Job postings and matching

**Prefix:** `/api/jobs`

### Sectors

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/api/jobs/sectors` | Public | List all sectors |
| `POST` | `/api/jobs/sectors` | `super_admin` | Create a sector |
| `PUT` | `/api/jobs/sectors/:sector_id` | `super_admin` | Update a sector |
| `DELETE` | `/api/jobs/sectors/:sector_id` | `super_admin` | Delete a sector; 409 while roles or candidates use it |

### Job postings

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/api/jobs/postings` | Public | Paged list of postings. `q`: title, department, work mode, skills. `sort`: `created_at`, `title`, `status`, `closes_at`. Filters: `status` (default `active`; staff may ask for the others or `all`), `level`, `sector_id` |
| `GET` | `/api/jobs/postings/:job_id` | Public | Get a single posting |
| `POST` | `/api/jobs/postings` | `recruiter`+ | Create a job posting |
| `PUT` | `/api/jobs/postings/:job_id` | `recruiter`+ | Update a job posting |
| `DELETE` | `/api/jobs/postings/:job_id` | `recruiter`+ | Delete a job posting |

`POST` and `PUT` accept `assessment_settings`, an object with how the job's
assessments are run and scored. Settings left out keep their value, and `null`
puts the job back on the defaults. Staff get the complete object with every
posting; public responses never include it. An assessment keeps the settings
its job had when it was scheduled.

They also accept `blind_review` (`true` or `false`, default `false`; staff only).
While it is on, reviewers get `Candidate #<id>` instead of the name, no email or
phone, and `403` for the resume, until an assessment is scheduled or the
application is decided. Such rows have `person_hidden: true`. Admins who manage
applications still see the person.

Reviewers' candidate responses carry `screening_breakdown`: what the match score is
made of (`rule_score`, `ai_reason`, `matched_skills`, `missing_skills`, `experience`,
`min_experience`, `experience_gap`, `blind`), or `null` for older applications.

| Setting | Values | Default |
|---------|--------|---------|
| `duration_minutes` | 10 to 240 | 60 |
| `mcq_count` | 1 to 30 | 10 |
| `mcq_difficulty` | `mixed`, `easy`, `medium`, `hard`; applies to generated questions | `mixed` |
| `bank_share` | 0 to 100: percent of the MCQs taken from the job's question banks; the rest are generated | 100 |
| `scenario_count` | 0 to 5; 0 leaves the section out | 3 |
| `coding` | `optional` (whoever schedules decides), `always`, `never` | `optional` |
| `coding_difficulty` | `easy`, `medium`, `hard` | `medium` |
| `technical_weight` | 0 to 100: percent of the overall score; work style is the rest | 70 |
| `mcq_weight` | 0 to 100: percent of the technical score; coding is the rest | 60 |
| `hire_threshold` | 1 to 100: overall score that recommends hiring | 70 |
| `review_threshold` | 0 to 100, below `hire_threshold`: recommends an interview | 50 |
| `proctoring` | `true`, `false` | `true` |

**Job posting fields:**

| Field | Type | Required |
|-------|------|----------|
| `title` | string | Yes |
| `required_skills` | string | Yes |
| `description` | string | No |
| `preferred_skills` | string | No |
| `min_experience` | number | No |
| `max_experience` | number | No |
| `department` | string | No |
| `work_mode` | string | No; `Remote`, `On-Site`, or `Hybrid` (defaults to `On-Site`) |
| `sector_id` | string | No |
| `status` | string | No; `active`, `paused`, `closed`, or `draft` |
| `employment_type` | string | No |
| `experience_level` | string | No |
| `salary_range` | string | No |
| `closes_at` | ISO 8601 datetime with a UTC offset | No; active roles must close in the future |
| `role_complexity_level` | string | No; defaults to `intermediate` |

`location` was a misleading legacy name and is rejected by write endpoints.
Clients must send `work_mode`; common work-mode spelling variants are normalized
to one of the three canonical values.

### Candidate-job matching

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/api/jobs/match-candidate` | `recruiter`+ | Queue AI matching for a candidate (`candidate_id`); answers `202` with `data.task` (kind `candidate_match`), whose `result.matches` holds the matches |
| `GET` | `/api/jobs/matches/:candidate_id` | `recruiter`+ | Get all job matches for a candidate |
| `GET` | `/api/jobs/postings/:job_id/candidates` | `recruiter`+ | Get matched candidates for a job, with `job_application_id` when the person already has an application for it |
| `PATCH` | `/api/jobs/matches/:candidate_id/:job_id` | `recruiter`+ | Confirm or reject a match with `{"status": "confirmed"}` or `{"status": "rejected"}` |

A match is only a suggestion. Confirming one for another job adds the person to
that job's pipeline as a separate application (or finds the one they already
have); the answer carries `application_id` and `application_created`, and the
original application is unchanged.

Recruiters and sector admins see only their own sector: both match lists leave
out other sectors' jobs and people, which an admin's matching may also
suggest. People in no sector stay visible.

### Audit log

```
GET /api/jobs/audit-log
```

Requires `super_admin`. Takes the same filters as
[`GET /api/admin/audit-log`](#audit-trail) and returns the entries as a plain
list (no paging cursor).

---

## Root endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/` | API info and health status |
| `GET` | `/api/health` | Liveness: `{"status": "ok", "demo_mode": <bool>}` |
| `GET` | `/api/health/ready` | Readiness (below) |
| `GET` | `/api/health/metrics` | Counts for the on-host monitor (process, requests, email, tasks). Answers only direct loopback calls; through the public site it is a 404 |
| `POST` | `/api/client-errors` | A browser error report (`message` required; `kind`, `name`, `stack`, `component_stack`, `path`), at most 16 KB. Scrubbed of personal data, logged, and sent to error tracking when `SENTRY_DSN` is set. Answers 204 |
| `GET` | `/api/privacy` | Public: the candidate privacy notice's `notice_version` and `retention` (`evidence_days`, `resume_days`; 0 keeps the data until an admin erases it) |
| `GET` | `/api/sitemap.xml` | Public: the sitemap named in `robots.txt`, with the public pages and every open role (no roles in `DEMO_MODE`) |
| `POST` | `/api/resume/read` | Fill in the application form from a resume (below) |
| `POST` | `/api/resume/upload` | Submit an application (below) |

**Readiness** answers 200 when PostgreSQL is reachable and the schema is
what this release needs, otherwise 503 (the deploy rolls back on a 503):

| Field | Values |
|-------|--------|
| `status` | `ready` or `not_ready` |
| `database` | `ok` or `unavailable` |
| `schema` | `current`, `ahead` (fine: a rollback stays possible), `behind` (run the migrations), or `unknown` |
| `code_runner` | `enabled`, `disabled`, `unavailable`, or `checking` |
| `video_relay` | `off` (STUN only), `on`, or `misconfigured` |

**Resume reading** takes `multipart/form-data`: `file` (PDF or DOCX) and
`privacy_notice_version`, checked as below. The answer holds `read` (false when
no text was found), `details` (`name`, `email`, `phone`, empty when not found)
and up to three `suggestions`: open roles whose skills the resume names, best
first, with `job_id`, `title` and `reasons` in words. It uses fixed rules, never
the AI provider, and stores nothing.

**Resume upload** takes `multipart/form-data`: `file` (PDF or DOCX), `job_id`,
`email`, `privacy_notice_version`, and optional `name` and `phone`. The email is
required because the application is stored before the resume is read.
`privacy_notice_version` must be the version from `GET /api/privacy`: missing
answers 400, an older one 409 (the notice changed; reload and agree again).
`job_id` is an open role, or `any` to let the hiring team choose: once the resume
is analysed, role suggestions are prepared for the team. Applying again to the
same job (or again to `any`) with the same email answers 409. The answer
holds only `candidate_id`, `application_status`, `analysis_status`
(`pending`: a background task reads the resume) and `selected_job` (null for `any`).

Uploaded files are never served publicly. Resumes are downloaded through
`/api/interviewer/candidates/:candidate_id/resume` and violation screenshots
through `/api/proctor/violations/:violation_id/screenshot` or
`/api/interviewer/violations/:violation_id/screenshot`, each behind its own
assignment check.

---

## Background tasks

```
GET /api/tasks/:task_id
```

Requires JWT. A task's state, for the person who queued it or an admin
(anyone else gets 404).

**Response:** `data.{id, kind, state, attempts, max_attempts, message,
created_at, started_at, finished_at, retry_at, subject, created_by, label,
can_retry, result}`. `state` is `queued`, `running`, `succeeded`, `failed` or
`cancelled`; `result` is set only once it succeeded, and `message` explains a
failure. A bulk upload adds `progress` and `items[]` (see
[Bulk upload](#bulk-upload)).

---

## WebSocket events

**Transport:** Socket.IO over WebSocket (`/socket.io/`)

The WebSocket server handles real-time WebRTC signaling for live proctoring.

The connection itself is authenticated through the Socket.IO `auth` payload;
unauthenticated connections are refused:

- Candidate: `{role: "candidate", assessment_id, access_token}`
- Staff: `{role: "staff", assessment_id, token: <JWT>}`. Allowed for the assigned
  interviewer or proctor, and for recruiters and sector admins in the candidate's sector.

### Client to server

| Event | Payload | Description |
|-------|---------|-------------|
| `join_as_candidate` | `{assessment_id}` | Candidate joins proctoring room |
| `join_as_interviewer` | `{assessment_id}` | Staff member joins to monitor; each gets an anonymous `viewer` id |
| `get_ice_servers` | `{assessment_id}` | Acknowledged with the `RTCPeerConnection` settings (below) |
| `webrtc_offer` | `{assessment_id, offer, viewer}` | Forward the candidate's SDP offer to that viewer |
| `webrtc_answer` | `{assessment_id, answer}` | Forward a viewer's SDP answer to the candidate |
| `ice_candidate` | `{assessment_id, candidate, target, viewer}` | Forward an ICE candidate (`target` is `interviewer` or `candidate`) |
| `video_state` | `{assessment_id, state, route, viewer}` | Report a video connection change, for the logs |
| `get_active_assessments` | `{}` | Request active room list |

Several staff members can watch one candidate at once: the candidate keeps one
peer connection per viewer, and signalling is routed by `viewer`. A message
without one is sent to every viewer (tabs opened before viewers existed).

`get_ice_servers` answers through the Socket.IO acknowledgement with
`{iceServers, iceTransportPolicy, expiresAt, relay}`, or `{error}`. TURN
credentials are made per request and expire; only a socket still allowed to
watch (staff) or a live assessment (candidate) gets them, at most 10 requests
a minute per socket. Without a TURN relay (`video_relay: "off"`) the list holds
STUN servers only.

`video_state` takes `state` (`connecting`, `connected`, `failed`, `closed`) and
an optional `route` (`direct` or `relay`). Each change is logged as a
`proctoring_video` event, never as a violation; a connection may report at most
60 changes.

### Server to client

| Event | Recipient | Description |
|-------|-----------|-------------|
| `joined` | Joining client | Room join confirmation with peer presence info |
| `candidate_joined` | Interviewers | Candidate entered the room |
| `candidate_disconnected` | Interviewers | Candidate left the room |
| `interviewer_joined` | Candidate | A viewer joined (`{viewer}`); starts that viewer's WebRTC offer |
| `interviewer_disconnected` | Candidate | A viewer left (`{assessment_id, viewer}`) |
| `webrtc_offer` | That viewer | Forwarded SDP offer |
| `webrtc_answer` | Candidate | Forwarded SDP answer, with the sender's `viewer` |
| `ice_candidate` | Target peer | Forwarded ICE candidate (with `viewer` when it goes to the candidate) |
| `active_assessments` | Requester | List of active assessment rooms |
| `error` | Caller | Error message |

---

## Webhooks

`POST /api/webhooks/resend` takes Resend's delivery reports and saves them in the
email log: `email.delivered` as `delivered`; `email.bounced`, `email.failed` and
`email.suppressed` as `bounced` with the reason. Other events are accepted and
ignored. A report must carry a valid signature (`svix-id`, `svix-timestamp`,
`svix-signature`) made with `RESEND_WEBHOOK_SECRET` within the last five minutes;
otherwise the answer is `401`, or `503` while no secret is set.
