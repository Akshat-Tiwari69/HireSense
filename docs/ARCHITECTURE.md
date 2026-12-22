# System architecture

This document describes the architecture, design decisions, and key
components of the HireSense platform.

## High-level design

HireSense uses a decoupled architecture separating the user
interface (React SPA) from the data and logic layer (Flask REST API +
PostgreSQL). Real-time proctoring uses Socket.IO for WebRTC signaling
alongside the REST API.

```mermaid
graph TD
    subgraph "Client Layer"
        Browser[Browser / SPA]
    end

    subgraph "Frontend — React + Vite"
        Router[React Router DOM]
        Pages[Page Components]
        UI[shadcn/ui + Radix UI]
        Editor[Code Editor]
        WebRTC[WebRTC video]
        SIO_Client[Socket.IO Client]
    end

    subgraph "Backend — Flask + Socket.IO"
        API[Flask REST API]
        Auth[Auth Service — JWT]
        Resume[Resume Parser + AI Analyzer]
        Matcher[Job Matching Engine]
        QGen[AI Question Generator]
        Email[Email Service]
        Proctor[Proctoring Engine]
        WS[Socket.IO Server]
        Tasks[Background Task Runner]
    end

    subgraph "Data Layer"
        DB[(PostgreSQL)]
        Pool[Connection Pool]
        Uploads[Private Upload Folder]
    end

    subgraph "Services"
        OpenAI[OpenAI]
        SMTP[SMTP / Resend]
        Runner[Sandboxed Code Runner]
        TURN[TURN Relay, optional]
    end

    Browser --> Router
    Router --> Pages
    Pages --> UI
    Pages --> Editor
    Pages --> WebRTC
    Pages --> SIO_Client

    Pages -->|REST / JSON| API
    SIO_Client -->|WebSocket| WS

    API --> Auth
    API --> Tasks
    API --> Email
    API --> Proctor
    Tasks --> Resume
    Tasks --> Matcher
    Tasks --> QGen

    Resume --> OpenAI
    Matcher --> OpenAI
    QGen --> OpenAI
    Email --> SMTP
    API --> Runner
    WebRTC -.->|strict networks| TURN

    API --> Pool
    Pool --> DB
    API --> Uploads
```

## Backend architecture

The backend is built with Flask and follows a modular, service-oriented
structure. Each domain has its own blueprint registered on the main
application.

### Module overview

| Module | Responsibility |
|--------|---------------|
| `app.py` | Application setup, JWT configuration, blueprint registration, error handling, health routes |
| `run.py` | Development server entry point |
| `auth.py` | Login, demo login, current user, JWT verification |
| `password_routes.py`, `password_reset.py`, `frontend_url.py` | Forgotten-password links by email and changing your own password |
| `admin_routes.py` | Composes the admin blueprint from `admin_users.py`, `admin_candidates.py`, `admin_content.py` (bulk upload, AI enhance, question banks), and `admin_analytics.py` |
| `permissions.py` | The one permission matrix: which role may do what, checked by every staff route and Socket.IO |
| `interviewer_routes.py` | Hiring review API — candidate review, scheduling, results, decisions |
| `interviewee_routes.py` | Composes the candidate blueprint from `interviewee_session.py` (token verify/start, remaining time), `interviewee_answers.py` (answers, code runs, completion), and `interviewee_monitoring.py` (violations, time sync) |
| `resume_routes.py` | Public application upload (`/api/resume/upload`) |
| `proctor_routes.py` | Proctoring API — session lists, claiming, violations, evidence, statistics |
| `job_routes.py` | Job postings, sectors, AI candidate-job matching, audit logs |
| `task_routes.py`, `background_tasks.py`, `task_handlers.py` | Slow AI and document work queued in PostgreSQL and run in the worker; status at `/api/tasks/<id>` |
| `document_text.py`, `resume_screening.py`, `resume_redaction.py` | Reading untrusted PDF/DOCX files in a limited child process, screening a resume against a job, and hiding the person from the AI |
| `assessment_questions.py`, `mcq_answers.py` | Building each assessment's question set, and canonical MCQ answer keys |
| `assessment_sweeper.py` | Closing assessments that candidates abandoned |
| `assessment_review.py`, `session_integrity.py` | What a reviewer reads before deciding: answers, code, test results, integrity events and the proctor's verdict |
| `code_harness.py`, `code_runner_turns.py` | Wrapping candidate code for tests, and one runner call at a time per candidate |
| `proctoring_ice.py` | STUN and TURN servers for live proctoring video |
| `audit_trail.py`, `admin_audit.py` | One `audit_log` row per privileged action, and the admins' filtered view |
| `privacy_settings.py`, `privacy_routes.py`, `data_retention.py`, `candidate_privacy.py`, `admin_privacy.py` | The privacy notice version, retention periods and hourly purge, and a candidate's export and erasure |
| `sitemap_routes.py` | The sitemap of public pages and open roles |
| `log_setup.py`, `error_tracking.py`, `ops_metrics.py`, `ops_routes.py` | JSON logs with request ids, optional error tracking, the monitor's metrics, browser error reports |
| `listing.py` | One way to page, search, filter and sort for every list, with a fixed largest page |
| `calendar_invite.py`, `json_provider.py` | Calendar files for invitations, and ISO 8601 dates in every response |
| `schema_version.py` | The newest migration this release needs, for the readiness check |
| `db_config.py` | PostgreSQL connection management and query compatibility |
| `user_db.py`, `candidate_db.py`, `assessment_db.py`, `proctoring_db.py`, `email_db.py` | Domain-specific data access |
| `resume_parser.py` | PDF/DOCX text extraction and basic skill matching |
| `resume_analyzer.py` | AI-powered resume evaluation (pros/cons, recommendations) |
| `job_matcher.py` | Rule-based + AI candidate-job matching |
| `ai_question_generator.py` | AI-generated MCQs, coding problems, and test cases |
| `questions_bank.py` | Static fallback question repository |
| `question_banks.py` | Uploaded question banks: checking, attaching to jobs and sectors, sampling and statistics |
| `email_service.py`, `email_templates.py`, `templates/email/` | Dual-transport email delivery (Resend API + SMTP), and the Jinja2 files every email is made from |
| `assessment_reminders.py` | Queues the reminders a day and an hour before an assessment |
| `webhook_routes.py` | Resend's signed delivery reports, which mark bounced emails |
| `websocket_server.py` | Socket.IO server for WebRTC signaling |
| `rate_limiter.py` | Per-endpoint request rate limiting |
| `security_headers.py` | HTTP security header middleware |
| `request_logger.py` | Request logging with timing and user tracking |
| `storage_config.py` | Private upload root (`UPLOAD_FOLDER`) and path containment checks |
| `code_runner_config.py` | Whether code execution is enabled, and the runner's Piston-compatible endpoint |
| `demo_mode.py` | `DEMO_MODE` switch |
| `datetime_utils.py` | Timezone-aware parsing of client datetimes |

### Blueprint registration

```
/api/auth          → auth_bp, password_bp
/api/admin         → admin_bp, admin_tasks_bp
/api/interviewer   → interviewer_bp
/api/interviewee   → interviewee_bp
/api/proctor       → proctor_bp
/api/jobs          → jobs_bp
/api/tasks         → tasks_bp
/api               → resume_bp   (POST /api/resume/upload)
/api               → ops_bp      (GET /api/health/metrics, POST /api/client-errors)
/api               → privacy_bp  (GET /api/privacy)
```

`admin_bp` and `interviewee_bp` are thin parents that register the domain
sub-blueprints listed above (users, candidates, analytics, content, audit,
privacy; session, answers, monitoring).

### Performance optimizations

The backend includes several optimizations for production workloads:

- **Connection pooling** — `psycopg2.pool.ThreadedConnectionPool` with
  bounds from `DB_POOL_MIN`/`DB_POOL_MAX` (defaults 1 and 8, at most 20) and an
  acquire timeout (`DB_POOL_ACQUIRE_TIMEOUT_SECONDS`).
- **Statement timeout** — `DB_STATEMENT_TIMEOUT_MS` caps long-running queries.
- **Query optimization** — Dashboard endpoints aggregate in SQL instead of
  issuing per-row queries.
- **Background tasks** — Resume screening, bulk uploads, question-bank parsing
  and AI writing help never run inside a request. The request queues a task in
  PostgreSQL and answers `202`; the worker runs up to
  `BACKGROUND_TASK_CONCURRENCY` at a time, retries a failed task with backoff
  (an admin can queue it again), and the browser polls `/api/tasks/<id>`. Documents are read in a child process
  with CPU, memory, page and time limits.

### AI integration

OpenAI is optional. Every request goes through `ai_provider.ask_json`, which:

- picks the task's model: `gpt-6-luna` by default, `OPENAI_MODEL` to change it, and
  `OPENAI_RESUME_MODEL`, `OPENAI_MATCHING_MODEL`, `OPENAI_QUESTIONS_MODEL` or
  `OPENAI_WRITING_MODEL` for one kind of work. Reasoning models get
  `max_completion_tokens` and `reasoning_effort` (`OPENAI_REASONING_EFFORT`, default
  `none`), gpt-4-era models `max_tokens` and `temperature`.
- makes the reply follow a JSON schema. The features still check every value.
- applies the timeout and retries, with a longer wait before each retry.
- logs and stores (`ai_usage`) the task, tokens, time and estimated cost, never text.
- refuses to start when `AI_ENABLED=false`, or when the month's estimated cost has
  reached `AI_MONTHLY_BUDGET_USD`.

Every feature falls back to deterministic logic when AI is off, has no key, is out of
budget or fails. Because a fallback is silent, check a new model or prompt with
`python scripts/ai_eval.py --model <name>`: it runs a small golden set of made-up
resumes and jobs and fails when an answer is wrong or did not come from the AI. The
test suite runs the same set against the local rules. The main uses are:

1. **Resume Analyzer** — Evaluates candidate resumes against job
   requirements. Generates structured analysis with pros, cons,
   recommendation tier, and confidence score. Falls back to rule-based
   analysis when the API is unavailable. The AI never sees who the applicant
   is: `resume_redaction.py` first removes the name, contact details, address,
   date of birth, gender and similar (`AI_BLIND_SCREENING=false` turns that
   off). It finds direct identifiers, not every hint, such as a college name.
   `test_blind_screening.py` checks that swapping the person changes neither
   the requests nor the score. A low score is `Needs Review`, never a rejection,
   and `screening_breakdown` keeps what the score is made of.

2. **Job Matcher** — Computes rule-based skill and experience match scores,
   then uses AI to re-rank the top 5 matches with reasoning.

3. **Question Generator** — Produces personalized MCQs, coding problems
   with test cases, and psychometric scenarios based on the intersection
   of a candidate's skills and the job description. The question banks attached
   to the job (`question_banks.py`) supply their share of the MCQs first, and
   the static `questions_bank.py` fills in whatever generation fails to write.

Admins also use AI to rewrite job descriptions (AI Enhance) and to extract
questions from uploaded question-bank documents.

## Frontend architecture

The frontend is a single-page application built with React 19 and Vite 8.

### Routing structure

| Route | Page | Access |
|-------|------|--------|
| `/` | Landing page | Public |
| `/login` | Login (plus one-click demo sign-in when `DEMO_MODE` is on) | Public |
| `/jobs` | Job listings (`/careers` redirects here) | Public |
| `/apply`, `/apply/:jobId` | Application form | Public |
| `/assessment#token=…` | Assessment interface | Token stored in the fragment to keep it out of HTTP access logs |
| `/privacy`, `/terms` | Legal pages | Public |
| `/dashboard` | Hiring dashboard (`/interviewer-dashboard` redirects here) | JWT (interviewer, recruiter, sector_admin) |
| `/admin` | Admin dashboard (`/admin-dashboard` redirects here) | JWT (admin, super_admin) |
| `/proctor` | Proctor dashboard (`/proctor-dashboard` redirects here) | JWT (proctor) |
| `*` | 404 not found | Public |

### Component organization

```
src/
├── App.jsx              # Routes
├── main.jsx             # Entry point
├── pages/               # Route-level pages (Landing, Login, Jobs, Apply,
│                        #   Assessment, Interviewer/Admin/Proctor dashboards, Legal, NotFound)
├── components/
│   ├── ui/              # shadcn/ui primitives (button, card, dialog, etc.)
│   ├── admin/           # Admin dashboard tabs and modals
│   ├── assessment/      # Lobby, MCQ, coding (CodeMirror), and work-style sections
│   ├── interviewer/     # Candidate details, answer review, integrity summary, scheduling
│   ├── workspace/       # Dashboard shell, metric cards, status badges
│   ├── common/          # Loading screens and spinners
│   ├── ProctorMonitor.jsx   # Proctor-side WebRTC viewer
│   ├── ProtectedRoute.jsx   # Role-gated routes
│   └── ErrorBoundary.jsx
├── contexts/            # AuthContext (staff session)
├── services/            # Axios API client and staff session storage
├── hooks/               # Toasts, demo mode, paged lists, job postings, candidate camera stream, face checks
├── lib/                 # Assessment, code drafts, integrity, proctoring, privacy, date helpers
└── test/                # Vitest setup
```

### Key patterns

- **State management** — `AuthContext` holds the staff session; everything
  else is component-level state.
- **Data fetching** — A single Axios client that only allows relative `/api`
  URLs. It calls the same origin by default (`VITE_API_BASE_URL` can override
  it); in development Vite proxies `/api` and `/socket.io` to the backend.
  Staff requests send the JWT, and assessment requests send the
  `X-Assessment-Token` header.
- **Component library** — Radix UI primitives wrapped with Tailwind CSS
  via shadcn/ui for accessible, consistent UI components.
- **Code editor** — CodeMirror 6, loaded only for the coding section, with
  per-language grammar chunks, Tab support, a Python/JavaScript picker and test
  runs through the backend. Unsaved code is kept on the device
  (`lib/codeDrafts.js`), and a plain text area takes over if the editor cannot
  load. Both carry `data-code-editor="true"`.
- **Real-time proctoring** — Socket.IO client + the browser's `RTCPeerConnection` (`src/lib/videoConnection.js`)
  video streaming from candidate to proctor, with ICE servers (and short-lived
  TURN credentials) fetched per session.
- **Face checks** — `hooks/useFaceDetection.js` lazy-loads MediaPipe's
  FaceDetector for proctored sessions only; the decision logic is in
  `lib/proctoring.js`.

## Security architecture

### Authentication

- HS256 JWTs sent as `Authorization: Bearer` headers; lifetime set by
  `JWT_ACCESS_TOKEN_MINUTES` (default 60, allowed 5–480)
- Sessions slide: the browser renews the token while its user is active and asks
  "Stay signed in?" two minutes before an idle session expires. After
  `STAFF_SESSION_MAX_HOURS` (default 12) everyone signs in again
- Signing out ends the session on the server (`revoked_sessions`)
- Tokens are rejected when the account was deleted or updated after login
  (role, password, or any other change), so edits end existing sessions.
  Changing your own password answers with a new token and ends the others
- Password reset links are signed, expire, and work once; the token travels in
  the URL fragment, and the forgot-password answer never says whether an
  account exists
- Candidates use a per-assessment capability token; only its SHA-256 hash is stored
- Token verification endpoint for frontend session validation

### Authorization

- Role-based access control with six staff roles (`super_admin`, `admin`,
  `sector_admin`, `recruiter`, `interviewer`, `proctor`)
- Decorators per blueprint enforce allowed roles; job and sector routes use a
  minimum-level hierarchy
- Sector-scoped access for sector admins and recruiters; interviewers and
  proctors see only assessments assigned to them

### Data protection

- Parameterized SQL queries prevent injection attacks
- Input validation on emails, IDs, and payload shapes
- Uploaded files are validated by content (PDF/DOCX/ZIP structure), renamed,
  and stored in a private upload folder served only through authorized endpoints
- 10 MB resume limit, 11 MB request body limit
- Password hashing with Werkzeug (`generate_password_hash`)
- Row-level security on every table in Supabase as defence in depth
- Every privileged action is written to `audit_log` in the same transaction
- Consent records name the privacy notice version; screenshots and resume files
  are purged after their retention periods, and a candidate's data can be
  exported or erased

### HTTP hardening

API responses set:

- Content-Security-Policy: `default-src 'none'; frame-ancestors 'none'`
- X-Frame-Options: DENY
- X-Content-Type-Options: nosniff
- X-XSS-Protection: 0
- Referrer-Policy: no-referrer
- Permissions-Policy denying camera, microphone, geolocation, payment, and USB
- Strict-Transport-Security outside development
- Cache-Control: no-store on sensitive and authenticated responses

The static site's own headers, including a Permissions-Policy that allows the
camera for the assessment page, are set by Caddy in `deploy/Caddyfile.hiresense`.
Its CSP allows scripts from the site only, plus `'wasm-unsafe-eval'` so the face
detector's WebAssembly can compile.

### Rate limiting

| Endpoint | Limit |
|----------|-------|
| Default | 5000 requests/day, 1000 requests/hour |
| Login | 10 requests/minute |
| Demo login | 20 requests/minute |
| Forgot password | 5/minute and 20/hour per client; 3 per 15 minutes and 6/day per email address |
| Reset password | 10 requests/minute |
| Change password | 10/minute, 30/hour |
| Resume upload | 10 requests/hour |
| Bulk upload | 5 requests/hour |
| AI enhance | 30 requests/hour |
| Question bank upload | 10 requests/hour |
| Code run | 30 requests/minute |
| Coding answer submission | 6/minute and 30/hour per assessment |
| Coding draft | 10/minute and 240/hour per assessment |
| Violation report | 120/minute; screenshot evidence 6/minute and 20/hour per assessment |
| Task status | 120 requests/minute |
| Browser error report | 10/minute, 60/hour |
| ICE servers (Socket.IO) | 10/minute per socket |

Limits are kept in memory in the single worker and reset on every restart. Set
`REDIS_URL` to keep them in Redis instead, which several workers need; while
Redis is unreachable, each worker counts in memory.

## Real-time architecture

The proctoring system uses a room-based WebSocket architecture for
real-time communication.

```mermaid
sequenceDiagram
    participant C as Candidate Browser
    participant S as Socket.IO Server
    participant P as Proctor Browser

    C->>S: connect (auth: role=candidate, assessment_id, access_token)
    P->>S: connect (auth: role=staff, assessment_id, JWT)
    C->>S: join_as_candidate {assessment_id}
    S->>P: candidate_joined
    P->>S: join_as_interviewer {assessment_id}
    S->>C: interviewer_joined {viewer}

    C->>S: get_ice_servers (ack: STUN, TURN credentials)
    Note over C,P: WebRTC signaling begins, one connection per viewer

    C->>S: webrtc_offer {sdp, viewer}
    S->>P: webrtc_offer {sdp}
    P->>S: webrtc_answer {sdp}
    S->>C: webrtc_answer {sdp, viewer}

    C->>S: ice_candidate {candidate, viewer}
    S->>P: ice_candidate {candidate}
    C->>S: video_state {state, route}

    Note over C,P: Video flows peer to peer, or through the TURN relay
```

The Socket.IO handshake is authenticated: candidates present their assessment
token, and staff present a JWT for a role that may view that assessment
(assigned interviewer or proctor, or in-sector recruiter/sector admin). Each
assessment runs in an isolated room (`proctoring_rooms.py`), held in the worker's
memory, or in Redis when `REDIS_URL` is set so that several workers can serve the
same session. Each staff viewer gets an anonymous viewer id,
so several staff can watch one session. The server only relays signaling;
video flows peer to peer, or through a TURN relay on strict networks when
`PROCTORING_TURN_PROVIDER` is set (Cloudflare's TURN service or a coturn
server with a shared secret; credentials are short-lived and made per
session). `video_state` events are logged, never recorded as violations.
Rooms are cleaned up when participants disconnect.

Violation detection runs entirely in the candidate's browser, which reports
each event to `POST /api/interviewee/assessment/:id/violation`, with an
optional screenshot stored as private evidence. Face detection uses MediaPipe,
with the model and WebAssembly files self-hosted by the app (no CDN), so no
video leaves the browser for analysis. Reported types are `tab_hidden`,
`focus_lost`, `copy_paste`, `no_face`, `multiple_faces`,
`face_detection_unavailable`, and `camera_interrupted`. The WebAssembly
runtime needs `'wasm-unsafe-eval'` in the site's Content-Security-Policy (set
in `deploy/Caddyfile.hiresense`). Reviewers see the events as an integrity
summary next to the proctor's verdict; neither changes a score.

## Deployment architecture

```mermaid
graph LR
    subgraph "VPS (1 vCPU)"
        Caddy[Caddy<br/>static frontend + reverse proxy]
        BE[Gunicorn<br/>1 worker, threads]
        Runner[hiresense-runner<br/>sandboxed, no network]
        Mon[Monitor timer]
        Up[(Private uploads)]
    end
    DB[(Supabase PostgreSQL<br/>pooler)]

    Client[Browser] -->|HTTPS| Caddy
    Caddy -->|/api, /socket.io| BE
    BE --> Up
    BE -->|127.0.0.1:2000| Runner
    Mon --> BE
    BE -->|TLS verify-full| DB
```

- **Frontend** — `npm run build` output served directly by Caddy.
- **Backend** — `hiresense.service` runs Gunicorn with one worker on
  `127.0.0.1:5000`, a thread for each request and socket (`backend/gunicorn.conf.py`).
  More workers need Redis; see
  [deploy/README.md](../deploy/README.md#workers).
- **Database** — Supabase PostgreSQL through the IPv4 pooler, as the restricted
  `hiresense_app` role.
- **Code runner** — candidate code runs in a socket-activated systemd service
  with no network, as throwaway uids with tight limits.
- **Releases** — GitHub Actions deploys `main` after the checks pass; the host
  builds an immutable release, installs the Caddy site file, smoke-tests the
  public site, and rolls back if readiness or the smoke test fails.
- **Operations** — a monitor timer checks the service and emails alerts, logs
  are JSON lines with request ids, and backups run nightly once configured.

See [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) and
[deploy/README.md](../deploy/README.md) for details.
