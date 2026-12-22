# Deployment Guide

How HireSense is built, deployed, and operated in production. Host-level setup
(users, Caddy, systemd, secrets, the code runner, monitoring, backups and the
public demo) is covered step by step in [deploy/README.md](../deploy/README.md);
this guide explains the overall shape and the day-to-day release flow.

---

## Production Topology

```
Browser ──HTTPS──▶ Caddy ──┬── static files: compiled React app (frontend/dist)
                           └── /api, /socket.io ──▶ Gunicorn (1 worker, threads, 127.0.0.1:5000)
                                                        │
                                                        ├── PostgreSQL (Supabase pooler, TLS verify-full)
                                                        ├── Code runner (hiresense-runner, 127.0.0.1:2000, sandboxed)
                                                        ├── OpenAI (optional, deterministic fallbacks)
                                                        ├── Resend or SMTP (email)
                                                        └── TURN relay for proctoring video (optional, Cloudflare or coturn)
```

- **Host:** a single 1-vCPU ARM VPS shared with other sites.
- **Frontend:** built with `npm run build` and served directly by Caddy. There is
  no Node process in production. The build includes the face detector's
  WebAssembly runtime (`/mediapipe`) and model (`/models`), so no CDN is used.
- **Backend:** `hiresense.service` runs
  `gunicorn app:app_with_socketio`, which reads `backend/gunicorn.conf.py`: one
  worker with a thread for each request and socket. The background task runner and
  the abandoned-assessment sweep run in it too. Never add `--preload`. More workers
  need Redis; see [Workers](../deploy/README.md#workers).
- **Code runner:** `hiresense-runner.socket` and `hiresense-runner.service` run
  candidate Python and JavaScript in a locked-down, socket-activated service
  with no network (see [Code runner](../deploy/README.md#code-runner)).
- **Database:** Supabase PostgreSQL through its IPv4 pooler. The runtime connects
  as the restricted `hiresense_app` role; schema changes use a separate
  administrator URL that the service never receives.
- **Uploads:** resumes and proctoring screenshots are written to the private
  directory `/var/lib/hiresense/uploads` (`UPLOAD_FOLDER`), never a public path.
- **Secrets:** `/etc/hiresense/hiresense.env` (`0600`, root-owned). The helpers
  that need a secret (`hiresense-db-upgrade`, `hiresense-set-turn`) ask for it at
  a hidden prompt in your own SSH session; edit the files with `sudoedit`.

The systemd units, the Caddy site, and the deployment scripts live in
[`deploy/`](../deploy/).

---

## Release Flow

1. A pull request runs the **Quality and deploy** workflow
   (`.github/workflows/quality-and-deploy.yml`):
   - **backend** (Python 3.12): `pip-audit`, the migration command against a
     PostgreSQL service (fresh install, upgrade, status), the schema contract,
     `ruff check backend`, `pytest` with the PostgreSQL-backed tests and the
     backup round trip, and the coverage floors (`scripts/check_coverage.py`).
   - **frontend** (Node 24): `npm ci`, `npm audit --omit=dev --audit-level=high`
     and `npm run check` (tests with coverage floors, lint, dead-code check, build).
   - **e2e**: the browser tests in [`e2e/`](../e2e/README.md) run the whole hiring
     flow in Chromium against the production build and a real backend.
2. Merging to `main` runs the same checks. When all three pass, the `deploy` job
   connects over SSH as the restricted `hiresense-deploy` account and runs
   `deploy <commit-sha>`.
3. On the host, `/usr/local/sbin/deploy-hiresense` builds an immutable release
   under `/opt/hiresense/releases` (the 5 newest are kept), switches
   `/opt/hiresense/current` atomically, restarts the service and waits for
   `/api/health/ready`. It then installs the release's
   `deploy/Caddyfile.hiresense` when it changed and the site policy allows it,
   and smoke-tests the public site through Caddy: the API, the web app, a
   Socket.IO handshake and every security header. If any step fails, it puts the
   previous Caddy file and release back.

The deploy command, the Caddy site policy, the migration helper, systemd units
and the code runner never update themselves: a release that changes them needs
a separate administrator install (see [Caddy](../deploy/README.md#caddy)). A
Caddy change the policy refuses, such as a new host name, is also installed by
hand.

---

## Database Changes

Schema changes ship as numbered migrations in `database/migrations`, and each
release names the newest one it needs. `/api/health/ready` answers 503 with
`"schema": "behind"` while the database lacks it, so a release merged before
its migration is rolled back instead of serving errors.

Apply a migration before merging its pull request. In your own SSH session,
give the commit you are about to merge:

```bash
sudo hiresense-db-upgrade <40-character-git-sha>
```

It asks for the Supabase `postgres` password at a hidden prompt and runs the
release's own `run_migration.py --status`, `--upgrade` and `--status` again.
From another machine, run the migration command from a checkout of the commit
(see [Schema migrations](../deploy/README.md#schema-migrations)):

```bash
python backend/scripts/run_migration.py --status    # what is applied and pending
python backend/scripts/run_migration.py --upgrade   # apply the pending ones
```

Use `--schema` only for a fresh, empty database. In production the runner
requires the administrator URL. It also creates or rotates the `hiresense_app`
login, installs RLS policies and the limited grants, and verifies the role. See
[database/README.md](../database/README.md) for the schema contract and
[DATABASE.md](DATABASE.md) for the data model.

### First Staff Accounts

Create the first admin, interviewer, and proctor with the seeder, then manage
everyone else from the Admin Dashboard:

```bash
SEED_ADMIN_PASSWORD=... SEED_INTERVIEWER_PASSWORD=... SEED_PROCTOR_PASSWORD=... \
  python database/seed_users.py --db-url "$DATABASE_ADMIN_URL"
```

Any password variable you leave out is generated and printed once. Staff can
later change their own password, or reset a forgotten one by email.

---

## Production Environment

The full list of variables is in `backend/.env.example`; [SETUP.md](SETUP.md)
describes them. Production must set at least:

| Variable | Value / purpose |
|----------|-----------------|
| `APP_ENV` | `production` (enables the strict startup checks) |
| `DATABASE_URL` | `hiresense_app` pooler URL with `sslmode=verify-full` and `sslrootcert` |
| `JWT_SECRET_KEY` | Random secret, 32+ characters |
| `FRONTEND_URL` / `CORS_ORIGINS` | The public site origin. Invitation and password reset links use `FRONTEND_URL` |
| `TRUST_PROXY_HOPS` | `1` (Caddy) |
| `UPLOAD_FOLDER` | `/var/lib/hiresense/uploads` |
| `ALLOW_INSECURE_DEV_SECRET` | `false` |
| `DB_POOL_MIN` / `DB_POOL_MAX` | `1` / `8` |
| `CODE_RUNNER_ENABLED` / `CODE_RUNNER_URL` | `true` and the local runner, once it is installed; with `false`, only non-technical assessments can be scheduled |
| `RESEND_API_KEY` or `SMTP_*` | An email provider. Invitations, decisions and password reset links need one |

Optional: `OPENAI_API_KEY`, `DEMO_MODE`, `DEFAULT_TIME_ZONE`, `ORG_NAME` and
`EMAIL_LOGO_URL` for the emails, `RESEND_WEBHOOK_SECRET` for bounce reports, the
`PROCTORING_TURN_*` relay settings (set them with `hiresense-set-turn`), the
retention periods `RETENTION_EVIDENCE_DAYS` and `RETENTION_RESUME_DAYS`, and
`SENTRY_DSN` for error tracking without personal data. `REDIS_URL`
keeps rate limits and live proctoring rooms in Redis, and `WEB_CONCURRENCY` sets
the number of workers; the single production worker needs neither.

Generate a JWT secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

---

## Health Checks

| Endpoint | Purpose |
|----------|---------|
| `GET /api/health` | Liveness. Returns `{"status": "ok", "demo_mode": <bool>}` |
| `GET /api/health/ready` | Readiness. Checks PostgreSQL and the schema version; answers `503` when the database is unreachable or `"schema"` is `"behind"`. Also reports `code_runner` (`enabled`/`disabled`/`unavailable`/`checking`) and `video_relay` (`off`/`on`/`misconfigured`) |

`.github/workflows/production-health.yml` checks readiness every 30 minutes,
and an on-server monitor emails alerts (see
[Monitoring and alerts](../deploy/README.md#monitoring-and-alerts)).
Logs go to the systemd journal as JSON lines with request ids:
`journalctl -u hiresense.service`.

---

## Operations

| Task | Where |
|------|-------|
| Monitoring, alerts, heartbeat and error tracking | [Monitoring and alerts](../deploy/README.md#monitoring-and-alerts) |
| Encrypted nightly backups and the restore drill | [Backups](../deploy/README.md#backups) and [RESTORE.md](../deploy/RESTORE.md) |
| Retention of screenshots and resumes, export and erasure | [Candidate data](../deploy/README.md#candidate-data) |
| A TURN relay for proctoring video on strict networks | [Live proctoring video](../deploy/README.md#live-proctoring-video) |
| Slow AI and document work | [Background tasks](../deploy/README.md#background-tasks) |
| The public demo and its nightly reset | [Public demo deployment](../deploy/README.md#public-demo-deployment) |

Password reset by email needs an email provider and `FRONTEND_URL`, and is off
in `DEMO_MODE`.

---

## Known Limitations

- **One host:** several workers are supported with Redis
  ([Workers](../deploy/README.md#workers)), but uploads are files on this host, so
  another host needs a shared volume first.
- **Proctoring video on strict networks:** without a TURN relay, video uses
  public STUN servers only and can fail across restrictive or symmetric NAT
  networks. Readiness shows `"video_relay": "off"` until one is set.

---

## Other Platforms

The old Railway files (`backend/Procfile`, `nixpacks.toml`, `runtime.txt`) and
the Node static server were removed in 1.0. To deploy elsewhere, run the same
Gunicorn command, serve `frontend/dist` as static files with `/api` and
`/socket.io` proxied to the backend (or set `VITE_API_BASE_URL` at build time),
send the headers in `deploy/Caddyfile.hiresense` (the CSP needs
`'wasm-unsafe-eval'` for the face checks), use a persistent private volume for
`UPLOAD_FOLDER`, and apply the same environment rules as above.

---

## Related Documentation

- [deploy/README.md](../deploy/README.md) — host installation, operations and the public demo
- [SETUP.md](SETUP.md) — local development and environment variables
- [ARCHITECTURE.md](ARCHITECTURE.md) — system design
- [database/README.md](../database/README.md) — schema contract and migrations
