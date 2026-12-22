# HireSense — AI-Powered Recruitment Platform

**Case study:** [tiwaribabu.in/projects/hiresense](https://tiwaribabu.in/projects/hiresense)

> **Team:** Akshat (Backend) | Shaivi (Frontend) | Prashanth (Database)

HireSense is a full-stack AI-enabled hiring platform that handles the complete recruitment pipeline — from resume submission and AI analysis through technical assessments with live proctoring to final hiring decisions.

---

## Tech Stack

| Layer | Technologies |
|-------|-------------|
| Frontend | React 19, Vite, Tailwind CSS, shadcn/ui, CodeMirror 6 |
| Backend | Flask 3.1, Flask-JWT-Extended, Flask-Limiter, Flask-CORS, Gunicorn |
| Database | PostgreSQL 15+ (Supabase in production), numbered migrations |
| AI | OpenAI GPT-4o-mini (resume analysis, question generation, job matching), with built-in fallbacks |
| Realtime | Socket.IO + WebRTC (live proctoring), with an optional TURN relay |
| Proctoring | MediaPipe face detection, run in the candidate's browser |
| Email | Resend API or SMTP |
| Testing | pytest (with PostgreSQL), Vitest, Playwright |

---

## What It Does

| Feature | Description |
|---------|-------------|
| Resume Parsing & AI Analysis | Extracts skills/experience, generates pros/cons and match scores, as background tasks |
| Job Matching | Rule-based + AI re-ranking of candidate-to-job fit; one application per person and job |
| Assessment Engine | MCQ, coding challenges (Python and JavaScript, run in a sandboxed code runner), work-style scenarios; a pre-start lobby, answers saved as you go, and a code editor with drafts |
| Live Proctoring | WebRTC video to one or more proctors, face checks in the browser, and tab, window focus, copy-paste and camera events with snapshots |
| Hiring Review | Interviewers see answers, submitted code, section scores and an integrity summary; proctors record a verdict on each session |
| Role-Based Dashboards | Admin, hiring review (Interviewer, Recruiter, Sector Admin), Proctor, and a token-based candidate assessment page |
| Email Automation | Assessment invitations with a calendar file, rejections, final decisions, password reset links |
| Privacy and Audit | Consent records, retention periods, candidate data export and erasure, and an audit trail of privileged actions |
| Public Demo Mode | Optional `DEMO_MODE` with one-click staff sign-in and a nightly reset |

---

## User Roles

| Role | Access |
|------|--------|
| Admin | Full system — users, candidates, jobs, sectors, question banks, analytics, email and audit logs |
| Super Admin | Admin access, plus creating, editing, and deleting admin and super admin accounts |
| Sector Admin | Hiring review, candidates and jobs within their sector |
| Recruiter | Hiring review, candidates and job postings within their sector |
| Interviewer | Candidate review, assessment scheduling, final decisions for assigned candidates |
| Proctor | Live session monitoring, integrity events, and a verdict on each session |
| Candidate | No account: job listings, application submission, and an emailed assessment link |

Every staff member can change their own password and reset a forgotten one by
email.

---

## Setup

### Prerequisites

- Python 3.12 (CI and production; 3.10 is the minimum)
- Node.js 22.12–24 and npm 10+
- PostgreSQL 15+ (or a Supabase project)
- OpenAI API key (optional; deterministic fallbacks are built in)

### Backend

```bash
cd backend

# Create virtual environment
python -m venv venv
source venv/bin/activate    # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Create .env file — see docs/SETUP.md for all variables
cp .env.example .env        # then fill in values

# Initialize a fresh database. For an existing installation, use --upgrade.
python scripts/run_migration.py --schema

# Create the first admin, interviewer, and proctor accounts
python ../database/seed_users.py

# Start server (development)
python run.py
```

Server runs at `http://localhost:5000`

### Frontend

```bash
cd frontend

# Install dependencies
npm install

# Create .env.local from the public frontend template
cp .env.example .env.local
npm run dev
```

App runs at `http://localhost:5173`. The Vite dev server proxies `/api` and
`/socket.io` to the backend on port 5000.

---

## Documentation

All documentation lives in `docs/`. Start with the index:

| Document | What it covers |
|----------|----------------|
| [docs/DOCUMENTATION_INDEX.md](docs/DOCUMENTATION_INDEX.md) | Full doc index + quick API reference |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System design, data flows, module responsibilities |
| [docs/BACKEND_FLOW_MAP.md](docs/BACKEND_FLOW_MAP.md) | End-to-end request, database, lifecycle, and failure-boundary map |
| [docs/BACKEND_FILE_REFERENCE.md](docs/BACKEND_FILE_REFERENCE.md) | Every backend Python file and its functions |
| [docs/DATABASE.md](docs/DATABASE.md) | All tables, relationships, indexes |
| [docs/API.md](docs/API.md) | Complete REST API reference with examples |
| [docs/PROCTOR_USER_SETUP.md](docs/PROCTOR_USER_SETUP.md) | Proctor accounts and the proctor dashboard |
| [docs/ROLES.md](docs/ROLES.md) | Role definitions, permissions, access control |
| [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md) | How production is built and deployed (VPS, Caddy, GitHub Actions) |
| [deploy/README.md](deploy/README.md) | Host setup, secrets, Caddy, and the public demo |
| [database/README.md](database/README.md) | Schema contract, migrations, and validation |
| [docs/SETUP.md](docs/SETUP.md) | Local setup and the main settings |
| [e2e/README.md](e2e/README.md) | The browser tests of the whole hiring flow |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each release |

---

## Production

Production runs on a single VPS: Caddy serves the built React app and proxies
`/api` and `/socket.io` to one Gunicorn worker, and a sandboxed,
socket-activated runner executes candidate code. Pushes to `main` run the
quality checks in GitHub Actions and, when they pass, deploy an immutable
release over SSH, install the Caddy site file, smoke-test the public site and
roll back on failure. A monitor emails alerts, and
[deploy/README.md](deploy/README.md#backups) describes encrypted nightly backups
with a tested restore. See [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md).

Known limits of the current deployment:

- One host: several workers need only Redis
  ([deploy/README.md](deploy/README.md#workers)), several hosts also a shared
  upload volume.
- Without a TURN relay, proctor video can fail across restrictive or symmetric
  NAT networks. The relay is optional and set with `hiresense-set-turn` (see
  [deploy/README.md](deploy/README.md#live-proctoring-video)).

---

## Branch Strategy

`main` is the only long-lived branch and is deployed automatically. Work happens
on short-lived feature branches that are merged into `main` through pull
requests once the GitHub Actions checks pass.

---

## Quality Checks

```bash
# Frontend: unit tests with coverage floors, lint, dead-code analysis, and production build
cd frontend
npm run check
npm audit --omit=dev

# Backend: tests, coverage floors, and static checks
cd ../backend
pip install -r requirements-dev.txt
pytest --cov --cov-report=json:coverage.json
python scripts/check_coverage.py coverage.json
ruff check .

# Database: static schema contract check (no database needed)
cd ..
python database/validate_schema.py
```

The PostgreSQL-backed backend tests (for example `tests/test_hiring_flow_db.py`)
run when `HIRESENSE_TEST_DATABASE_URL` and `HIRESENSE_TEST_APP_DATABASE_URL`
point at a throwaway database, and are skipped otherwise. CI runs them on every
pull request, together with the browser tests of the whole hiring flow
([e2e/README.md](e2e/README.md)).

---

## License and Contributing

HireSense is released under the [MIT License](LICENSE). See
[CONTRIBUTING.md](.github/CONTRIBUTING.md) for how to propose a change,
[SECURITY.md](.github/SECURITY.md) for reporting a vulnerability privately, and
[CHANGELOG.md](CHANGELOG.md) for what changed in each release.
