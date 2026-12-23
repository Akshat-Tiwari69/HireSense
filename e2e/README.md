# Browser tests

These Playwright tests run HireSense the way people use it: a production build
of the frontend, the real backend under gunicorn, Redis, and a fresh
PostgreSQL database with the full schema and every migration. CI runs them on
every pull request (the `e2e` job in `.github/workflows/quality-and-deploy.yml`),
and nothing deploys unless they pass.

| Test | What it covers |
|------|----------------|
| `tests/hiring-flow.spec.js` | The whole path from application to hire: a job is posted, an applicant applies with a resume that fills in the form, the interviewer schedules the assessment, a proctor claims it, the candidate opens the emailed link, passes the camera check, answers and submits, the interviewer hires, and the invitation and decision emails are recorded. |
| `tests/staff-dashboards.spec.js` | The admin, interviewer and proctor workspaces open, and every admin and proctor tab loads without a server error. |
| `tests/bulk-upload.spec.js` | The admin's resume import takes a ZIP of PDFs and adds each candidate. |
| `tests/accessibility.spec.js` | axe finds no WCAG 2.1 A or AA violation on any public page (desktop and phone), workspace tab or main dialog; dialogs return the keyboard focus; and an assessment with a coding section is completed with the keyboard alone (its API is stubbed, because no code runner runs here). |
| `tests/live-proctoring.spec.js` | A proctor watches a candidate's camera live, leaves and comes back, while each of them uses a different backend: the two share only the database and Redis, as several workers do. |
| `tests/staff-password.spec.js` | A staff member changes their password from the workspace: this tab stays signed in, their other session ends, and only the new password signs in. It uses the super admin account, which no other test uses, and puts the old password back. |

## What is real and what is not

- **Email:** `DEMO_MODE=true`, so every email is recorded in `email_logs` and
  shown in the admin's email activity, and none is sent.
- **AI:** no `OPENAI_API_KEY`, so resume analysis and questions use the
  built-in fallbacks (keyword matching and the question bank).
- **Code runner:** off (`CODE_RUNNER_ENABLED=false`), so the flow schedules a
  non-technical assessment: multiple-choice questions and work-style scenarios.
  The coding section is covered by the backend and frontend unit tests.
- **Camera:** Chromium's fake camera (`--use-fake-device-for-media-stream`).

## Run them locally

You need Python 3.12 with `backend/requirements.txt` installed, Node 24, a
PostgreSQL server you can create databases on, and a Redis on port 6379.

```bash
# 1. Build the frontend once (and again after frontend changes)
cd frontend && npm ci && npm run build && cd ..

# 2. Install Playwright and its Chromium
cd e2e && npm ci && npx playwright install chromium && cd ..

# 3. Create the test database: schema, migrations and staff accounts.
#    It is dropped and recreated each time, so its name must end in _e2e.
export E2E_DATABASE_ADMIN_URL=postgresql://postgres:postgres@localhost:5432/hiresense_e2e
export E2E_DATABASE_URL=postgresql://hiresense_app:e2e-only-password@localhost:5432/hiresense_e2e
python e2e/prepare_database.py

# 4. Run the tests. Playwright starts two backends on ports 5000 and 5001 and
#    their frontend previews on ports 4173 and 4174, so stop anything else using them first.
cd e2e && npx playwright test
```

Step 3 sets the `hiresense_app` role's password to the one in
`E2E_DATABASE_URL`. Roles belong to the whole PostgreSQL server, so on a
server that also holds your development database, use the same password
there or a separate server for the tests.

Optional settings:

- `E2E_PYTHON`: the Python that runs gunicorn (default `python`), for example
  a virtualenv's `.venv/bin/python`.
- `E2E_REDIS_URL`: the Redis to use (default `redis://127.0.0.1:6379/0`).
- `E2E_CHROMIUM`: a Chromium binary to use instead of Playwright's own.
- `E2E_UPLOAD_FOLDER`: where uploaded resumes go (default a temporary folder).
- `E2E_STAFF_PASSWORD`: the staff accounts' password (default
  `hiresense-e2e-only`); set it for both `prepare_database.py` and the tests.

Every run adds candidates with new names, so the tests can run again without
step 3; run it when you want an empty database. Staff sign in through the API
once per run (`global-setup.js`), and the hiring flow and the password test sign
in through the form: 8 sign-ins a run, under the limit of 10 a minute. Each run
comes from an address of its own, so earlier runs do not count. Repeating the hiring
flow (`--repeat-each`) can pass that limit; a refused
sign-in fails within 20 seconds and says which role it was.

The backend's log is in `e2e/logs/backend.log`. A failed test keeps a trace and
a screenshot in `e2e/test-results/`; open a trace with
`npx playwright show-trace <path to trace.zip>`. In CI the same files are
uploaded as the `e2e-results` artifact of a failed run.

## Database-backed backend tests

The same flow also runs without a browser in `backend/tests/test_hiring_flow_db.py`,
which checks every database row and permission along the way. It and the other
database-backed backend tests run when `HIRESENSE_TEST_DATABASE_URL` (an owner)
and `HIRESENSE_TEST_APP_DATABASE_URL` (the `hiresense_app` role) point at a
database with the current schema whose name ends in `_ci` or `_test`. CI sets
both; see the backend job.
