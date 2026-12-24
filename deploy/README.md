# HireSense production deployment

Production uses Caddy for the compiled React application and a single hardened
Gunicorn worker for Flask and Socket.IO. This is deliberate for a small host:
Caddy serves static assets without a second Node process, while the worker gives
each request and each WebSocket connection a thread of its own.

The installed deployment command creates immutable releases under
`/opt/hiresense/releases`, atomically switches `/opt/hiresense/current`, checks
database readiness, and rolls back if the new backend does not become ready.
The GitHub workflow deploys only a commit on `main`, and only after backend and
frontend checks pass.

Host state:

- application secrets: `/etc/hiresense/hiresense.env` (`0600`, root:root)
- persistent private uploads: `/var/lib/hiresense/uploads`
- backend service: `hiresense.service`
- static site and reverse proxy: Caddy
- deployment command: `/usr/local/sbin/deploy-hiresense <git-sha>`

Three unprivileged principals keep the deployment boundary narrow:

- `hiresense-deploy` can only trigger the root-owned deployment command over SSH;
  it owns no code, releases, or secrets.
- `hiresense-build` owns only the Git mirror and the release currently being built.
- `hiresense` runs the backend and can write only the persistent upload directory.

Final releases are `root:hiresense`, are not writable by the service or deployment
accounts, and are validated before reuse. Caddy must be a member of the
`hiresense` group so it can read the compiled frontend. The sudoers entry for
`hiresense-deploy` must use `NOPASSWD:NOSETENV` and name only
`/usr/local/sbin/deploy-hiresense`.

This host is shared with deployments that replace `/etc/caddy/Caddyfile`.
Install `Caddyfile.root` as `/etc/caddy/Caddyfile.root`, install
`caddy-hiresense-override.conf` under
`/etc/systemd/system/caddy.service.d/`, and keep the HireSense site at
`/etc/caddy/sites.d/hiresense.caddy`. The override makes Caddy load both the
replaceable primary file and every independently managed site fragment, so one
project cannot remove another project's virtual host during a reload.
`Caddyfile.root` is the sole owner of the `sites.d` import; do not repeat that
import in the replaceable `/etc/caddy/Caddyfile`. Validate
`/etc/caddy/Caddyfile.root` after every primary-file change and before reloading
the service. It is also the sole owner of Caddy's global-options block; the
replaceable primary and site fragments must contain site blocks only.

The stable entrypoint also moves Caddy's admin API from the TCP loopback port to
`/run/caddy/admin.sock`. The service drop-in creates that runtime directory for
the `caddy` user and all reloads target the permissioned socket, preventing
unprivileged application accounts from replacing the proxy configuration.
Require Caddy 2.6.1 or newer.

Before installation, verify that `/etc/caddy`, the primary and root Caddyfiles,
`sites.d`, and every imported fragment are root-owned, non-writable by group or
others, regular paths with no symlinks. Validate the composite root file, install
the drop-in, run `systemctl daemon-reload`, and use a one-time
`systemctl restart caddy` to create the runtime directory and move the admin API
to its socket. Verify that the socket exists, TCP port 2019 is closed, and every
shared site is healthy. Subsequent changes use `systemctl reload caddy`; a direct
reload of the replaceable primary file bypasses this shared-host protection.

The domain's DNS is on Cloudflare, and its proxy may sit in front of the sites.
`Caddyfile.root` therefore trusts `CF-Connecting-IP` only on connections from
Cloudflare's published ranges (<https://www.cloudflare.com/ips/>; refresh the
list when Cloudflare changes it), and the HireSense site sends that address to
Flask as the single `X-Forwarded-For` hop, so `TRUST_PROXY_HOPS=1` stays right
with or without the proxy. A direct connection keeps its own address, so a
forged header changes nothing. With the proxy on, Cloudflare's SSL/TLS mode must
be Full (strict): Caddy keeps its own certificates, and its HTTP challenge still
works through the proxy as long as Cloudflare does not redirect HTTP to HTTPS.

Production overrides must include:

```dotenv
APP_ENV=production
DATABASE_URL=postgresql://hiresense_app:URL_ENCODED_PASSWORD@POOLER_HOST:5432/postgres?sslmode=verify-full&sslrootcert=/etc/ssl/certs/supabase-prod-ca-2021.crt
FRONTEND_URL=https://hiresense.tiwaribabu.in
CORS_ORIGINS=https://hiresense.tiwaribabu.in
TRUST_PROXY_HOPS=1
UPLOAD_FOLDER=/var/lib/hiresense/uploads
ALLOW_INSECURE_DEV_SECRET=false
ALLOW_RUNTIME_ENV_MUTATION=false
DB_POOL_MIN=1
DB_POOL_MAX=8
DB_POOL_ACQUIRE_TIMEOUT_SECONDS=5
CODE_RUNNER_ENABLED=false
CODE_RUNNER_URL=
```

The runtime URL must authenticate as `hiresense_app`, not `postgres`, and must
request `sslmode=verify-full`; production startup fails closed for every weaker
mode. Install Supabase's `prod-ca-2021.crt` read-only at the configured
`sslrootcert` path and verify hostname validation on-host before cutover. The runtime
validates the connected PostgreSQL identity and refuses superuser, role-creation,
database-creation, replication, `BYPASSRLS`, inherited-role, and application-table
ownership privileges. The URL should use the IPv4-capable Supabase pooler; the
original direct database hostname is IPv6-only and is unreachable from this host.

Run migrations from an administrator shell with both `DATABASE_ADMIN_URL` and the
runtime `DATABASE_URL` set. In production the migration command requires the
separate administrator URL, creates or rotates the `hiresense_app` login from the
runtime URL password, removes role memberships, installs its RLS policies and
limited table/sequence grants, and verifies the resulting role. URL-encode reserved
characters in both connection strings. Never write either connection string to a
shell history or log.

Database migrations remain an explicit administrator operation. The runtime
service receives only the restricted Supabase application connection; automatic
deployments never receive the administrator database URL. The systemd unit also
removes `DATABASE_ADMIN_URL` even if it is accidentally left in the environment
file. Likewise, pushes to
`main` deploy the application and its Caddy site file, within the limits in
[Caddy](#caddy). Changes to Caddy's root file, systemd, the root-owned
deployment command, or database migrations require a separate audited
administrator install.

### Caddy

Every deploy installs the release's `deploy/Caddyfile.hiresense` as
`/etc/caddy/sites.d/hiresense.caddy` when it differs from the installed file
and the site policy allows it. Caddy on this host serves other projects' sites
too and holds their certificates, so the policy (`deploy/caddy_site_policy.py`,
installed by hand as `/usr/local/lib/hiresense-deploy/caddy_site_policy.py` and
never taken from the release it judges) lets the file change only how
HireSense's own host is served:

- site blocks for the hosts of the installed file only, on ports 443 and 80;
- no `import`, `{$VAR}`, `{env.*}` or `{file.*}`, global options, snippets,
  `tls`, `log`, `bind` or error routes;
- `reverse_proxy` only to `127.0.0.1:5000`, files only from
  `/opt/hiresense/current/frontend/dist`, and only plain handlers and matchers
  (headers, encoding, rewrites, redirects, static answers; no templates,
  metrics or expressions).

The policy adapts the file with `caddy adapt` and checks it with
`caddy validate`, both as `nobody`. A refused file stops the deploy before
anything changes, with the reasons in the deploy log. Otherwise the deploy:

1. switches the release and waits for the backend to be ready, as before;
2. keeps the installed site file as
   `/var/lib/hiresense-deploy-state/hiresense.caddy.previous` (a root-only
   folder that the deploy refuses to use if it is any account's home), installs
   the new one and runs `systemctl reload caddy` (Caddy keeps its running
   configuration when it refuses a reload);
3. smoke-tests the site through Caddy on this host, as the `hiresense` user:
   `deploy/check_public_site.py --after-deploy --connect-to 127.0.0.1
   --expect-headers-from deploy/Caddyfile.hiresense https://HOST/` checks
   readiness, the home page and its hashed script, a client-side route, a
   Socket.IO handshake, and every header the site file sets or removes.

If a step fails, the deploy puts the previous site file back, reloads Caddy and
returns to the previous release. The release's frontend build may hold only
plain files and directories, because Caddy reads it with its own rights.

A change the policy refuses, such as a new host name, is installed by hand:

```bash
sudo install -m 0644 -o root -g root /opt/hiresense/current/deploy/Caddyfile.hiresense \
  /etc/caddy/sites.d/hiresense.caddy
sudo caddy validate --config /etc/caddy/Caddyfile.root --adapter caddyfile
sudo systemctl reload caddy
```

The deploy command, the policy and the migration command never update
themselves. Install all three from the release being deployed, and again when a
release changes them:

```bash
release=/opt/hiresense/current
sudo install -m 0755 -o root -g root "$release/deploy/deploy-hiresense" /usr/local/sbin/deploy-hiresense
sudo install -D -m 0644 -o root -g root "$release/deploy/caddy_site_policy.py" \
  /usr/local/lib/hiresense-deploy/caddy_site_policy.py
sudo install -m 0700 -o root -g root "$release/deploy/hiresense-db-upgrade" /usr/local/sbin/hiresense-db-upgrade
```

Before the first deploy with the policy, compare the installed site file with
the release's (`sudo sha256sum` both): the next deploy replaces a hand-edited
file with the one in git.

Before 1.0.0 the deploy kept that copy in `/var/lib/hiresense-deploy`, the
`hiresense-deploy` account's home, and made the folder `root:root 0700` the
first time a release changed the site file. From then on sshd could not read
the account's `authorized_keys`, so GitHub's deploy step failed with
"Permission denied (publickey)". On a host that deployed with that version,
give the home back once, keep the old copy in the new folder, and install the
current deploy command (above):

```bash
sudo install -d -m 0700 -o root -g root /var/lib/hiresense-deploy-state
sudo mv /var/lib/hiresense-deploy/hiresense.caddy.previous /var/lib/hiresense-deploy-state/
sudo chown hiresense-deploy: /var/lib/hiresense-deploy
sudo chmod 0750 /var/lib/hiresense-deploy
```

### Schema migrations

Schema changes ship as numbered files in `database/migrations` (see
`database/README.md`). Each release names the newest one it needs in
`backend/schema_version.py`, and `/api/health/ready` answers 503 with
`"schema": "behind"` while the database lacks it. A release merged before its
migration therefore fails its readiness check and the deploy rolls it back
instead of serving errors. A database ahead of the release reports `"ahead"` and
stays ready, so rolling back remains possible.

Migrations keep the running release working, so apply them before merging. In
your own SSH session, give the commit you are about to merge (the pull
request's head):

```bash
sudo hiresense-db-upgrade <40-character-git-sha>
```

It prepares that commit's release without activating it, asks for the
Supabase `postgres` password at a hidden prompt, derives the administrator URL
from the runtime `DATABASE_URL` in the environment file, and runs the release's
own `run_migration.py --status`, then `--upgrade` when the database needs it,
then `--status` again. Each runs as a throwaway system user (systemd-run
`DynamicUser`) that can read the release and gets both URLs on its standard
input, never in its command line. Every step and its output, never a password,
goes to `/var/log/hiresense-db-upgrade.log` and to the journal
(`journalctl -t hiresense-db-upgrade`). `sudo hiresense-db-upgrade --check <sha>`
tests the install without the password or the database.

Without that command, for example from another machine, run the migration
command from a checkout of the commit with the backend requirements installed:

```bash
read -rs -p 'DATABASE_ADMIN_URL: ' DATABASE_ADMIN_URL && echo && export DATABASE_ADMIN_URL
read -rs -p 'DATABASE_URL (hiresense_app): ' DATABASE_URL && echo && export DATABASE_URL
export APP_ENV=production
python backend/scripts/run_migration.py --status     # lists what is pending
python backend/scripts/run_migration.py --upgrade
unset DATABASE_ADMIN_URL DATABASE_URL
```

Both URLs need `sslmode=verify-full`, with `sslrootcert` pointing at a local copy
of Supabase's CA certificate. If a merge deployed first, its readiness check
fails with `"schema": "behind"`, the deploy rolls back and prints the
`hiresense-db-upgrade` command for that release; run it, then run the
**Quality and deploy** workflow on `main` again.

A database installed before migrations were tracked (before December 2026)
has no history, and `--upgrade` refuses it. Adopt it first with
`backend/scripts/run_migration.py --upgrade` from commit `07337ac`, the last
release that carried the reconciliation script.

Technical assessments stay off (`CODE_RUNNER_ENABLED=false`) until the code
runner below is installed; non-technical hiring works without it.

One worker is enough for the current host and needs no Redis; see
[Workers](#workers). Live proctoring video needs a TURN relay on
strict networks; see [Live proctoring video](#live-proctoring-video).

## Workers

`backend/gunicorn.conf.py` belongs to the release and sets how Gunicorn runs:
threads, up to 256 of them, of which at most 192 can be open sockets. The service
file adds only the address and the timeouts. One worker held 50 live proctored
sessions (100 sockets) in `database/load_test_proctoring.py` while the dashboards
stayed under 100 ms.

A service file from before 1.1 asks for `--worker-class eventlet --workers 1`. It
keeps working: the release runs threads under the old name. To replace it:

```bash
sudo install -m 0644 -o root -g root /opt/hiresense/current/deploy/hiresense.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart hiresense.service
curl -s http://127.0.0.1:5000/api/health/ready
```

The new file cannot run a release from before 1.1, so put the old one back before
going back that far.

To run several workers, on this host or more, with the new service file:

1. Run a Redis that only the backends can reach, and set `REDIS_URL`. It then holds
   rate limits, live proctoring rooms, the messages between workers, and code-runner
   turns. If it stops, open proctoring sockets cannot exchange messages until it is
   back; the assessments themselves go on.
2. Set `WEB_CONCURRENCY` to the number of workers. Gunicorn refuses to start with
   more than one and no `REDIS_URL`.
3. Set `DB_POOL_MAX` so that workers times `DB_POOL_MAX` stays below what the
   database pooler allows. Each worker has a pool of its own.
4. Restart the service.

Browsers use WebSocket only, so the proxy needs no sticky sessions.

## Uploaded documents

Resumes (public applications and bulk uploads) and question banks are read by a
short-lived child Python process (`backend/document_text.py`), never inside the
Gunicorn worker. The worker waits on a pipe, so a slow or hostile file cannot
stall other requests or live proctoring, and a reader that hits a limit is
killed. Admins see why a file was refused (in the resume import results, the
**Tasks** list, or as "Not scored" on the application) and can upload a simpler
copy. These settings in `/etc/hiresense/hiresense.env` are optional:

| Setting | Default | Limit per file |
| --- | --- | --- |
| `DOCUMENT_PARSE_TIMEOUT_SECONDS` | 20 | Wall-clock time |
| `DOCUMENT_PARSE_CPU_SECONDS` | 15 | CPU time |
| `DOCUMENT_PARSE_MEMORY_MB` | 512 | Address space |
| `DOCUMENT_PARSE_MAX_PAGES` | 100 | PDF pages read (question banks over it are refused) |
| `DOCUMENT_PARSE_MAX_CONCURRENT` | 2 | Files read at once; others wait |

Keep `DOCUMENT_PARSE_MAX_CONCURRENT` times `DOCUMENT_PARSE_MEMORY_MB` within the
host's free memory. The backend refuses to start with a value outside its range.
The reader inherits this unit's sandbox, cannot write files or dump core, and
refuses network calls from Python. These limits contain resource use; they are
not a security boundary against an exploit in the PDF or DOCX libraries, which
the dependency audit in CI keeps patched.

## Background tasks

Slow work never runs inside a request. Screening a resume from the public form,
unpacking and screening a bulk upload (one task per resume), reading a question
bank, preparing a scheduled assessment's questions, role matching and AI writing
help are background tasks (`backend/background_tasks.py`, handlers in
`backend/task_handlers.py`). The request stores the work in the
`background_tasks` table and answers at once; the page then polls
`GET /api/tasks/<id>`. Admins see every task, and retry failed ones, under
**Tasks** in the admin workspace.

The runner lives in the Gunicorn worker, like the abandoned-assessment sweep, so
it ships with ordinary deploys and needs no unit of its own. Never start
Gunicorn with `--preload`. A worker that stops normally (a deploy) hands its
running tasks back as it exits, without using up an attempt; if it is killed,
its tasks are queued again two minutes later. A failing task gets three
attempts, 30 seconds and then 2 minutes apart. After that an admin can retry it
once the cause is fixed, unless retrying cannot help (an unreadable file, a
deleted role), and its upload is kept until then. Finished tasks are deleted
after 30 days. Both settings are optional:

| Setting | Default | Meaning |
| --- | --- | --- |
| `BACKGROUND_TASK_CONCURRENCY` | 8 | Tasks run at once (1-16); bulk uploads always leave one free |
| `BACKGROUND_TASKS_ENABLED` | empty | Empty runs tasks in the Gunicorn worker; `false` stops them, and queued work waits |

A task spends most of its time waiting on the AI provider, which costs the event
loop nothing, and documents are still read at most
`DOCUMENT_PARSE_MAX_CONCURRENT` at a time. On a test server pinned to one CPU, a
100-resume upload with a 3-second AI provider took about two minutes at the
default, while other requests kept answering in a few milliseconds (median
3 ms, 95th percentile 15 ms). The demo seeder runs due tasks itself.

## Candidate data

Candidates agree to the privacy notice (`/privacy`) when they apply, and each
application stores that agreement in the audit trail with the notice's version
(`backend/privacy_settings.py`; a test keeps the frontend's copy equal). Change
the version whenever the notice's text changes.

Every hour the background runner deletes candidate files whose time is up, and
writes each purge to the audit trail. Both settings in
`/etc/hiresense/hiresense.env` are optional; 0 keeps the files until an admin
erases them, and the backend refuses to start with a value outside 0-3650:

| Setting | Default | Deleted |
| --- | --- | --- |
| `RETENTION_EVIDENCE_DAYS` | 90 | Proctoring screenshots, that many days after the application closed (hired or rejected); the integrity events stay |
| `RETENTION_RESUME_DAYS` | 365 | Resume files, that many days after the application last changed; the application and its screening stay |

The notice shows the periods in force. To answer a candidate's request, an
admin opens **Candidates**, finds an application from them and uses the
archive button: it covers every application from that email address. **Download
a copy** gives a ZIP of data.json with their files; **Erase** needs the email
typed back, deletes the applications with everything linked to them and the
emails logged to that address, and clears the IP address and browser from the
candidate's own audit entries. Backups still hold erased data until they
expire (see [Backups](#backups)).

## Code runner

Coding questions run candidate code in `deploy/runner/hiresense_runner.py`, a
small runner that speaks the part of Piston's v2 API the backend uses. Piston
itself has no working runtimes on this ARM host. The runner needs only the
system `python3` (3.10 or newer), `node`, util-linux (`prlimit`, `setpriv`,
`choom`) and systemd 248 or newer (Ubuntu 22.04, Debian 12 or later).

Candidate code is confined twice. `hiresense-runner.service` gives the runner and
everything it starts no network, a read-only system without homes, secrets or
uploads, a private 64 MB `/tmp` that cannot hold programs, a system-call filter,
and at most half of one CPU, 640 MB of memory and 96 tasks, so the API always
keeps the rest. Each program then runs as one of two otherwise unused uids
(61000 and 61001), with no capabilities, 3 s of time and CPU, 256 MB of memory
(for JavaScript, a 128 MB heap; V8's code range needs extra address space),
32 processes, 1 MB files and 64 KB of output. When a program ends, everything
left under its uid is killed and its files are deleted. The runner refuses to
start unless a self-test proves this on the host.

Each candidate has at most one program running at a time (in the public demo,
each visitor address too), and a solution's test cases are scored one after
another, so one candidate never holds more than one of the two slots. A hostile
submission of ten endless loops takes about 30 s to score while other
candidates' code keeps running in the second slot.

Install it as an administrator change, from the release being deployed:

```bash
cd /opt/hiresense/current
sudo useradd --system --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin hiresense-runner
getent passwd 61000 61001; getent group 61000 61001   # must print nothing
sudo install -D -m 0644 -o root -g root deploy/runner/hiresense_runner.py \
  /usr/local/lib/hiresense-runner/hiresense_runner.py
sudo install -m 0644 -o root -g root deploy/hiresense-runner.socket \
  deploy/hiresense-runner.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hiresense-runner.socket hiresense-runner.service
sudo journalctl -u hiresense-runner.service -n 20   # "Self-test passed (sandbox mode)"
```

Then attack it. This sends a fork bomb and memory bombs while other code runs,
an endless loop, an output flood, a disk fill, network and secret reads, and
attempts to kill the runner or outlive a run, and takes about a minute:

```bash
sudo python3 -I /opt/hiresense/current/deploy/runner/runner_selftest.py
```

Continue only when it prints `20/20 checks passed`. Then switch coding on in
`/etc/hiresense/hiresense.env`:

```dotenv
CODE_RUNNER_ENABLED=true
CODE_RUNNER_URL=http://127.0.0.1:2000/api/v2/execute
```

and install the current backend unit, which no longer forces the runner off:

```bash
sudo install -m 0644 -o root -g root deploy/hiresense.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart hiresense.service
curl -s http://127.0.0.1:5000/api/health/ready   # "code_runner": "enabled"
```

**Monitoring.** `/api/health/ready` reports `code_runner` as `enabled` (it ran a
test program in the last 30 s), `unavailable` (switched on but not running
programs, so coding questions fail), `disabled`, or briefly `checking`. A
broken runner never fails readiness or a deploy, but the monitor (see
[Monitoring and alerts](#monitoring-and-alerts)) alerts when a switched-on runner
stops working or its units fail. `journalctl -u hiresense-runner.service` logs
one line per run (language, status, exit code, time), never the code.

**Kill switch.** To stop all code execution at once:

```bash
sudo systemctl stop hiresense-runner.socket hiresense-runner.service
```

Runs then fail and coding answers are not saved ("please retry"). To also stop
scheduling technical assessments, set `CODE_RUNNER_ENABLED=false` and restart
`hiresense.service`. Undo with
`sudo systemctl start hiresense-runner.socket hiresense-runner.service`.

**Upgrades.** Releases do not update the runner, which runs outside
`/opt/hiresense`. When a release changes `deploy/runner/` or its units, repeat
the two `install` commands, run `systemctl daemon-reload` if a unit changed,
then `sudo systemctl restart hiresense-runner.service` and the attack script.
Restart it after upgrading Python or Node.js too, so the self-test runs again.
A restart ends programs that are running, so do it between assessments.

**Public demo.** The demo follows the same switch. Because demo visitors can
create their own assessments, `DEMO_MODE=true` also limits each visitor address
to one running program, on top of the usual limits (30 runs a minute per
address; 6 scored saves a minute and 30 an hour per assessment). Leave
`CODE_RUNNER_ENABLED=false` to keep code execution out of the demo; technical
roles then cannot be scheduled there.

**Troubleshooting.** If the runner exits with status 78, its log says what it
refused: a missing `node` (set `Environment=RUNNER_NODE=/path/to/node` with
`sudo systemctl edit hiresense-runner.service`; the path must be outside `/home`,
`/root` and `/opt/hiresense`), a slot id that belongs to an account or group (set
`RUNNER_UID_BASE` the same way), or code that could reach the network (the unit
is missing or systemd is too old). If port 2000 is taken, change `ListenStream=`
in the socket and `CODE_RUNNER_URL` together. The runner exits by itself and
systemd restarts it if it ever cannot clean a slot.

## Live proctoring video

Staff watch the candidate's camera over WebRTC, one connection per viewer. The
browsers first try a direct path, using STUN to learn their public addresses.
Symmetric NAT, blocked UDP and firewalls that allow little more than port 443
stop that, and then the video needs a TURN relay. Without one the monitor says
"Video connection failed". Through a relay the video stays encrypted end to end
(DTLS-SRTP): the relay sees addresses and timing, not the picture.

The backend hands out the ICE servers over the proctoring socket
(`get_ice_servers`), only to a candidate whose assessment is running or to staff
assigned to it. TURN credentials are made per request and expire, so nothing
secret is in the frontend bundle. Readiness reports `video_relay`: `off`, `on`,
or `misconfigured` (a wrong setting turns the relay off; the reason is logged at
startup). Each side logs connection changes as `proctoring_video` events
(`journalctl -u hiresense | grep "Proctoring video"`): connecting, connected
(direct or relay), failed or closed. A failed connection is never recorded as a
proctoring violation, because it is the network, not the candidate. The
candidate's browser retries after 2, 8 and 30 seconds, and a connection still
not up after 30 seconds counts as failed.

| Setting | Meaning |
|---------|---------|
| `PROCTORING_TURN_PROVIDER` | `none` (default), `cloudflare` or `shared-secret` |
| `PROCTORING_TURN_KEY_ID`, `PROCTORING_TURN_KEY_SECRET` | Cloudflare: the TURN key's ID and secret |
| `PROCTORING_TURN_URLS`, `PROCTORING_TURN_SECRET` | shared-secret: comma-separated `turn:`/`turns:` URLs, and the server's `static-auth-secret` |
| `PROCTORING_TURN_TTL_SECONDS` | Credential lifetime, 600 to 172800 (default 18000, 5 hours). Keep it longer than your longest assessment, which a job can set to 4 hours: a relay will not renew expired credentials. |
| `PROCTORING_STUN_URLS` | Comma-separated `stun:` URLs, or `none`. Unset means Google's public STUN servers, as before. |
| `PROCTORING_ICE_TRANSPORT_POLICY` | `all` (default) or `relay`: every connection goes through the relay, so neither side learns the other's IP address. Video then cannot connect at all without a working relay. |

`deploy/hiresense-set-turn` sets these without a secret passing through chat or
shell history. Install it once, then run it in your own SSH session:

```bash
sudo install -m 0700 -o root -g root /opt/hiresense/current/deploy/hiresense-set-turn /usr/local/sbin/hiresense-set-turn
```

It saves the settings (keeping a copy of the env file as
`hiresense.env.before-turn`), restarts the backend and waits until readiness
reports the relay on. `sudo hiresense-set-turn off` goes back to STUN only.

### Cloudflare TURN

Recommended: it answers on ports 3478, 5349, 80 and 443 (UDP, TCP and TLS), so
it gets through firewalls that only allow web traffic, and it needs no open
ports on this server. Realtime gives 1,000 GB of egress a month free, then
$0.05 per GB (December 2026).

1. In the Cloudflare dashboard go to **Realtime > TURN Server** and create a
   TURN key. Copy its key ID and secret; the secret is shown only once.
2. Run `sudo hiresense-set-turn cloudflare <key ID>` and paste the secret when
   asked. It asks Cloudflare for test credentials first and saves nothing if
   that fails.

The backend asks Cloudflare for credentials at most about once an hour per
assessment and side, and keeps using STUN if Cloudflare cannot be reached. The
helper also sets `PROCTORING_STUN_URLS=none`, since Cloudflare's answer includes
its own STUN servers.

### Your own TURN server

Any TURN server with the TURN REST API shared secret works, such as coturn
(`apt install coturn`). Start from
[coturn/turnserver.conf.example](coturn/turnserver.conf.example): it relays
only to public addresses, so a relay can never reach services on this host or
its private network. Give the relay a DNS name, open UDP and TCP 3478, TCP 5349
(TURN over TLS, which needs a certificate for that name) and the UDP relay range
in both the cloud firewall and the host firewall, then run:

```bash
sudo hiresense-set-turn shared-secret "turn:turn.example.com:3478?transport=udp,turn:turn.example.com:3478?transport=tcp,turns:turn.example.com:5349?transport=tcp"
```

Port 443 belongs to Caddy, so networks that allow only port 443 still cannot
reach a relay on this host.

### Check the relay

Open a live monitor during an assessment: the badge says "Video connected
directly" or "Video connected through relay". To prove the relay itself works,
add `--relay-only` to the helper (or set `PROCTORING_ICE_TRANSPORT_POLICY=relay`
and restart): every connection must then say "through relay". Leave relay-only
on if you want no IP address to reach the other side.

## Monitoring and alerts

Three layers, each catching what the others cannot:

- **The monitor** (`deploy/monitor/hiresense_monitor.py`) runs on the server
  every minute. It alerts by Telegram and/or email when the backend stops
  answering or is not ready, the code runner breaks, requests fail with HTTP 5xx
  (5 or more in 5 minutes), an email fails to send, queued background work
  stops moving (10 minutes), the disk passes 80%, the last good backup is more
  than 30 hours old, or a timer job (the demo reset, backups, the restore drill)
  or the runner's units fail. A stopped backend alerts within
  three minutes. It alerts once when a check starts failing, every three hours
  while it still fails, and once when it recovers. The nightly demo reset does
  not count as an outage.
- **A heartbeat**: every run pings a Healthchecks.io check, which alerts when the
  pings stop, that is, when the server or the monitor is down.
- **The `Production health` workflow** checks the public site from GitHub every
  30 minutes (`deploy/check_public_site.py`): the API is ready, the web app,
  its script and a client-side route load, Socket.IO answers, and the headers
  match `deploy/Caddyfile.hiresense` (through the Cloudflare proxy, Cloudflare's
  own `Server: cloudflare` is accepted, since no setting removes it; the
  deploy's own check reaches Caddy directly and still requires Caddy's to be
  gone). It catches DNS, TLS and Caddy failures,
  and a server whose Caddy file drifted from git, and GitHub emails a failed run to whoever last changed its
  schedule. Set the repository variable `HIRESENSE_SITE_URL` if the domain
  changes.

What to do about each alert is in [RUNBOOK.md](RUNBOOK.md); every alert links
to it.

### Install the monitor

An administrator change, like the other units, from the release being deployed:

```bash
cd /opt/hiresense/current
sudo install -D -m 0644 -o root -g root deploy/monitor/hiresense_monitor.py \
  /usr/local/lib/hiresense-monitor/hiresense_monitor.py
sudo install -m 0600 -o root -g root deploy/monitor/monitor.env.example /etc/hiresense/monitor.env
sudoedit /etc/hiresense/monitor.env    # alert channels and the heartbeat URL
sudo install -m 0644 -o root -g root deploy/hiresense-monitor.service \
  deploy/hiresense-monitor.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

`deploy/monitor/monitor.env.example` explains every setting. Telegram needs a
bot token and your chat id; email needs Resend or SMTP details for the
monitor's own use (it never reads `/etc/hiresense/hiresense.env`). Send a test
alert, look at every check, then start the timer:

```bash
sudo systemd-run --pipe --wait --quiet -p DynamicUser=yes \
  -p EnvironmentFile=/etc/hiresense/monitor.env \
  /usr/bin/python3 -I /usr/local/lib/hiresense-monitor/hiresense_monitor.py --test-alert
sudo systemd-run --pipe --wait --quiet \
  -p EnvironmentFile=/etc/hiresense/monitor.env \
  /usr/bin/python3 -I /usr/local/lib/hiresense-monitor/hiresense_monitor.py --status
sudo systemctl enable --now hiresense-monitor.timer
```

`--status` runs as root here because the monitor's throwaway user cannot ask
systemd about units (`systemctl` answers "Transport endpoint is not
connected"). Under the timer, a root step in the unit
(`hiresense_monitor.py --save-unit-states`) records the units' states for it
before every run.

If the mail server refuses the login, the test alert says
`SMTPAuthenticationError` with the server's reason. For a Gmail account that
means an [app password](https://myaccount.google.com/apppasswords), not the
account's own password.

To prove it end to end, stop the backend for three minutes and wait for the
alert, then start it again and wait for the recovery message:

```bash
sudo systemctl stop hiresense.service; sleep 180; sudo systemctl start hiresense.service
```

The monitor runs as a throwaway system user with no privileges, and keeps its
state in `/var/lib/hiresense-monitor`. It reads `/api/health/ready` and
`/api/health/metrics` on the loopback address; the second answers only callers
on the server itself (through the public site it is a 404) and gives counts,
never names or addresses. Releases do not update the monitor: when one changes
`deploy/monitor/` or its units, repeat the `install` commands and
`sudo systemctl daemon-reload`.

### Heartbeat

On [healthchecks.io](https://healthchecks.io) (the free plan is enough), add a
check with a period of 1 minute and a grace time of 3 minutes, connect it to
your email or Telegram, and put its ping URL in `MONITOR_HEARTBEAT_URL`. Each
ping carries the names of the checks that are failing.

### Error tracking

Set `SENTRY_DSN` in `/etc/hiresense/hiresense.env` (a Sentry project, or a
self-hosted GlitchTip, which speaks Sentry's API) and restart
`hiresense.service`. Unhandled exceptions and errors the backend logs become
events tagged with their `request_id`, the release's commit and the route.
Browser errors reach the same project through the backend (`POST
/api/client-errors`), so the site's Content-Security-Policy stays as it is; each
distinct browser error is sent once an hour, at most 100 an hour in all.

Nothing personal is sent: no request bodies, cookies, query strings, users, IP
addresses or local variables, only the `User-Agent`, `Accept` and content
headers, and email addresses, phone numbers, JWTs and tokens are removed from
messages. Optional: `SENTRY_ENVIRONMENT` (default `APP_ENV`) and
`SENTRY_RELEASE` (default the deployed commit). Set alert rules in Sentry itself,
for example on every new issue.

### Logs

The backend logs JSON lines in production (`LOG_FORMAT=text` for plain text).
Each line written during a request has the request's id, which is also the
`X-Request-ID` header of every answer and the `request_id` of a 500 answer;
[RUNBOOK.md](RUNBOOK.md) shows how to search them. Assessment links' tokens
never reach the log.

Logs hold IP addresses and staff ids. To keep about a month of them and never
let them fill the disk (this applies to the whole host):

```bash
sudo install -D -m 0644 -o root -g root deploy/journald-hiresense.conf \
  /etc/systemd/journald.conf.d/hiresense.conf
sudo systemctl restart systemd-journald
```

## Backups

Every night at 02:15 India time, `hiresense-backup.timer` backs up the database
and the upload folder (resumes, question-bank files and proctoring screenshots)
to a bucket off this server:

- **One moment.** The database is dumped first (pg_dump, as `hiresense_app`),
  checked and read back in full, then stored with the upload folder in one
  restic snapshot, so every file a row points at is in the same backup.
- **Encrypted.** restic encrypts everything with `RESTIC_PASSWORD` before it
  leaves the server; the storage provider only ever holds encrypted data.
- **Kept** 7 daily, 4 weekly and 6 monthly (`BACKUP_KEEP_*`); older ones are
  removed. Each night also reads 5% of the stored data back to check it.
- **Watched.** A failed night alerts through the monitor, and so does a last
  good backup older than 30 hours. Every quarter
  `hiresense-backup-drill.timer` restores the latest backup into a temporary
  folder and checks it.

How to restore, and the drill log, are in [RESTORE.md](RESTORE.md).

Not in the backup: `/etc/hiresense/*.env` (keep those secrets in your password
manager), the systemd and Caddy files (they are in this repository) and the
releases (rebuilt from Git). Supabase's own daily backups (Pro plan and up,
kept 7 days, restorable only into the same project) are a second line; the free
plan has none. Backups keep data for up to 6 months after it is deleted from
HireSense; lower `BACKUP_KEEP_MONTHLY` if your retention policy needs less.

### Choose a bucket

Any S3-compatible bucket works. Use a private bucket for these backups only.

- **Backblaze B2** is the safer choice. Set the bucket's lifecycle to keep
  prior versions for 30 days, and give the server a key that cannot delete,
  limited to that bucket (B2 command-line tool 4 or newer):

  ```bash
  b2 key create --bucket BUCKET hiresense-backup listBuckets,listFiles,readFiles,writeFiles
  ```

  restic then hides old data instead of deleting it, and B2 deletes hidden data
  after 30 days, so someone who takes over this server still cannot erase the
  backups. `RESTIC_REPOSITORY` is `s3:https://s3.REGION.backblazeb2.com/BUCKET`.
- **Cloudflare R2:** an API token with Object Read and Write on the bucket,
  `RESTIC_REPOSITORY=s3:https://ACCOUNT_ID.r2.cloudflarestorage.com/BUCKET` and
  `AWS_DEFAULT_REGION=auto`. Its tokens can always delete.
- **Amazon S3:** an IAM user limited to the bucket.

### Install the backup

restic 0.16 or newer (`apt install restic` on Ubuntu 24.04 and Debian 13; on
older releases, the binary from restic's GitHub releases page) and a PostgreSQL
client at least as new as the database: compare `pg_dump --version` with
`SHOW server_version;` in Supabase's SQL editor. If the client is older (Ubuntu
24.04 ships 16, and Supabase's current platform runs 17), install the matching
`postgresql-client-17` from the PostgreSQL apt repository
(`sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh`).

Then, as an administrator change from the release being deployed:

```bash
sudo apt install restic postgresql-client
sudo useradd --system --no-create-home --home-dir /nonexistent \
  --shell /usr/sbin/nologin hiresense-backup
cd /opt/hiresense/current
sudo install -D -m 0644 -o root -g root deploy/backup/hiresense_backup.py \
  /usr/local/lib/hiresense-backup/hiresense_backup.py
sudo install -m 0600 -o root -g root deploy/backup/backup.env.example /etc/hiresense/backup.env
sudoedit /etc/hiresense/backup.env    # bucket, password, keys, BACKUP_DATABASE_URL
sudo install -m 0644 -o root -g root deploy/hiresense-backup.service \
  deploy/hiresense-backup.timer deploy/hiresense-backup-drill.service \
  deploy/hiresense-backup-drill.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

`deploy/backup/backup.env.example` explains every setting. Generate the
password with `openssl rand -base64 32`, and store it, the repository address
and the bucket's keys in your password manager now: they are all you need to
restore on a new server. Create the repository, make the first backup, prove it
restores, then start both timers:

```bash
sudo systemd-run --pipe --wait --quiet -p User=hiresense-backup \
  -p EnvironmentFile=/etc/hiresense/backup.env -p CacheDirectory=hiresense-backup \
  -E RESTIC_CACHE_DIR=/var/cache/hiresense-backup \
  /usr/bin/python3 -I /usr/local/lib/hiresense-backup/hiresense_backup.py init
sudo systemctl start hiresense-backup.service
journalctl -u hiresense-backup.service -n 20 -o cat
sudo systemctl start hiresense-backup-drill.service
journalctl -u hiresense-backup-drill.service -n 20 -o cat
sudo systemctl enable --now hiresense-backup.timer hiresense-backup-drill.timer
```

The same `systemd-run` command with `snapshots` instead of `init` lists the
backups that are kept. The job runs as its own account, which the application
cannot read; it can read the uploads (the `CAP_DAC_READ_SEARCH` capability) but
not change them, and it never sees `hiresense.env`. Like the monitor, releases do
not update it: when one changes `deploy/backup/` or the units, repeat the
`install` commands and `sudo systemctl daemon-reload`. When you rotate the
`hiresense_app` password, change `BACKUP_DATABASE_URL` too.

## Public demo deployment

Demo mode gives every visitor admin, interviewer, recruiter, or proctor access
to all hiring data (the recruiter's is limited to the Engineering sector). Staff accounts stay read-only for demo visitors, and the seeder
never touches non-demo staff, but treat every candidate record as public.

1. Back up any data you need to keep.
2. Add `DEMO_MODE=true` (and ideally `OPENAI_API_KEY`, so assessment questions
   match each role) to `/etc/hiresense/hiresense.env`, then restart the service.
3. Seed as the service user so resume files land in the upload directory:

   ```bash
   sudo systemd-run --pipe --wait --quiet --uid=hiresense --gid=hiresense \
     -p EnvironmentFile=/etc/hiresense/hiresense.env \
     -p UnsetEnvironment=DATABASE_ADMIN_URL \
     -p WorkingDirectory=/opt/hiresense/current \
     -E PYTHONDONTWRITEBYTECODE=1 \
     /opt/hiresense/current/.venv/bin/python database/seed_demo.py
   ```

   `systemd-run` reads the environment file exactly as the service does; sourcing
   it with bash breaks on the `&` inside `DATABASE_URL`. Like the service unit, it
   drops `DATABASE_ADMIN_URL` so the seeder never holds the administrator credential. Add `--reset` to the
   seed command to restore a clean demo later.

`/login` then offers one-click Admin, Interviewer, Recruiter, and Proctor
sign-in, and email is written to the admin Email activity log instead of being
sent. A demo account that is missing (for example the recruiter, right after
upgrading from a release without it) answers "Demo accounts are not set up"
until the seeder or the nightly reset runs again.

`--reset` runs only with `DEMO_MODE=true` in the environment; on a development or
test database it also needs `--yes-delete-everything <database name>`, and shows
what it would delete until you add that. It deletes every candidate, job, and
assessment plus the demo accounts, keeps all other staff accounts, and removes
uploaded files only inside the upload directory. On a demo that includes stored
uploads no row names any more, such as a question bank that was never read. AI usage
rows stay, because the monthly budget counts them and they hold no visitor data. To restore a clean demo every night at 03:30 India
time, install the timer (an administrator change, like the other systemd units).
The reset stops the API for its two-minute run and always starts it again:

```bash
sudo install -m 0644 -o root -g root deploy/hiresense-demo-reset.service deploy/hiresense-demo-reset.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hiresense-demo-reset.timer
```

Run a reset immediately with `sudo systemctl start hiresense-demo-reset.service`
and read its output with `journalctl -u hiresense-demo-reset.service`.

Suggested walkthrough: apply to a role from `/jobs` as a candidate, sign in as
Interviewer, review the new applicant, schedule an assessment two minutes out,
use **Copy link** on the confirmation and open it in a private window to take
the assessment, then return to record the decision. Rohan Mehta and Meera Nair
are pre-seeded as completed assessments awaiting a decision.

