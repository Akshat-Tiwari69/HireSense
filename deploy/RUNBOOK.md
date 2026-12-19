# HireSense runbook

What to do when an alert arrives. Each section below matches an alert's title.
Run the commands on the server.

Start with the monitor's own view, then the backend's recent log:

```bash
sudo systemd-run --pipe --wait --quiet -p DynamicUser=yes \
  -p EnvironmentFile=-/etc/hiresense/monitor.env \
  /usr/bin/python3 -I /usr/local/lib/hiresense-monitor/hiresense_monitor.py --status
journalctl -u hiresense.service --since "-15 min" -o cat
```

Production logs are JSON, one object per line. Every line written while a
request was handled carries its `request_id`, which is also the request's
`X-Request-ID` response header and the `request_id` of a 500 answer, so one id
finds everything about one failure:

```bash
journalctl -u hiresense.service --since today -o cat | grep 'REQUEST_ID'
journalctl -u hiresense.service --since "-1 hour" -o cat | grep -E '"level": "(ERROR|CRITICAL)"'
```

With error tracking on, the same id is the event's `request_id` tag in Sentry or
GlitchTip. Browser errors are tagged `source:frontend`.

To silence alerts during planned work, stop the timer and pause the heartbeat
check in Healthchecks.io; start both again afterwards:

```bash
sudo systemctl stop hiresense-monitor.timer
sudo systemctl start hiresense-monitor.timer
```

## Backend

"HireSense is not answering" or "is not ready" (two checks in a row, a minute
apart).

1. `systemctl status hiresense.service`. If it is `failed`, the last lines of
   `journalctl -u hiresense.service -n 80 -o cat` say why; a setting the
   backend refuses (for example `DATABASE_URL` without `sslmode=verify-full`)
   stops it at startup. Fix `/etc/hiresense/hiresense.env`, then
   `sudo systemctl restart hiresense.service`.
2. `curl -s http://127.0.0.1:5000/api/health/ready` names the cause:
   - `"database": "unavailable"`: Supabase is down (status.supabase.com), the
     pooler host changed, or the CA file at `sslrootcert` is missing.
   - `"schema": "behind"`: the release needs a migration. Run
     `sudo hiresense-db-upgrade <sha of the release>`
     ([Schema migrations](README.md#schema-migrations)).
3. A deploy that fails its readiness check rolls itself back; the **Quality
   and deploy** run on GitHub shows the failed release (see
   [Failed deploy](#failed-deploy)).

## Failed deploy

The **Quality and deploy** run on GitHub failed at its deploy step (GitHub
emails whoever pushed). The log's last lines say which step stopped it, and
every failure after activation leaves the previous release and Caddy file in
place:

- "The release's Caddy site file was refused": the change reaches beyond
  HireSense's own site (the reasons are listed). Nothing changed. If it is
  intended, install it by hand ([Caddy](README.md#caddy)) and run the workflow
  again.
- "Caddy refused the release's site file": `caddy validate` accepted the file
  on its own, but not together with the other sites on the server. Look at
  `journalctl -u caddy -n 30` for the reason, often a host another site file
  already defines.
- "New release failed its readiness check": the answer follows it. For
  `"schema": "behind"` it prints the `hiresense-db-upgrade` command to run;
  otherwise see [Backend](#backend).
- "The public smoke test of HOST failed": the `::error::` lines above it name
  the check. A Headers line means Caddy sends something other than
  `deploy/Caddyfile.hiresense` says; Socket.IO means `/socket.io/` no longer
  reaches the backend.
- "The deploy failed during activation": an unexpected error; the line before
  it names the command.
- "Permission denied (publickey)" before any of these: the server refused
  GitHub's deploy key, and nothing changed. `sudo journalctl -u ssh -n 50`
  gives sshd's reason. "Could not open user 'hiresense-deploy' authorized keys
  ... Permission denied" means the account cannot read its own home: see the
  repair at the end of [Caddy](README.md#caddy).

To retry, run the workflow again on `main`, or on the server
`sudo deploy-hiresense <sha>`.

## Code runner

Coding questions cannot run.

```bash
systemctl status hiresense-runner.socket hiresense-runner.service
journalctl -u hiresense-runner.service -n 50
```

Exit status 78 means the runner refused to start; [Code runner,
Troubleshooting](README.md#code-runner) lists the reasons. Restart it with
`sudo systemctl restart hiresense-runner.service`, between assessments if you
can. To stop scheduling technical assessments meanwhile, set
`CODE_RUNNER_ENABLED=false` and restart `hiresense.service`.

## Server errors

Requests failed with HTTP 5xx.

```bash
journalctl -u hiresense.service --since "-10 min" -o cat | grep -E '"status": 5[0-9]{2}'
```

Follow one `request_id` to its traceback (above). A 503 with "Code execution
service unavailable" is the code runner; one with "temporarily unavailable" is
usually the database. If a new release caused it, deploy the previous one while
you fix it (`ls -t /opt/hiresense/releases` lists the last five):

```bash
sudo /usr/local/sbin/deploy-hiresense PREVIOUS_40_CHARACTER_SHA
```

Then revert the bad commit on `main`, or the next push deploys it again.

## Email delivery

Emails failed to send. The admin dashboard's **Email activity** lists each one
with its reason; mistyped addresses are not counted.

- "SMTP authentication failed": the SMTP password changed or was revoked.
  Update `SMTP_PASS`, then restart `hiresense.service`.
- "Resend rejected request (HTTP 401)" or 403: the API key; 422: the sender's
  domain is not verified; 429: Resend's rate limit.
- "no email provider configured": `EMAIL_PROVIDER`, `RESEND_API_KEY` or the
  `SMTP_*` settings are missing.

The candidates listed did not get their message; contact them, or reschedule to
send a new invitation.

## Background tasks

Due work has waited without any task starting: resume screening, bulk uploads,
question sets and AI help are stuck. The admin dashboard's **Tasks** tab shows
the queue.

- The runner lives in the backend worker. `sudo systemctl restart
  hiresense.service` restarts it; running tasks are handed back to the queue.
- `BACKGROUND_TASKS_ENABLED=false` in `/etc/hiresense/hiresense.env` stops it.
- Tasks that keep failing usually mean the AI provider is down or its key was
  revoked; after fixing the cause, retry them from the **Tasks** tab.

## Disk space

```bash
df -h /
sudo du -xh --max-depth=2 /var /opt 2>/dev/null | sort -h | tail -15
journalctl --disk-usage
```

- Logs: `sudo journalctl --vacuum-size=500M`, and install the journald limits
  ([Logs](README.md#logs)).
- Releases: the deploy keeps five under `/opt/hiresense/releases`, each with
  its own virtualenv. They are pruned at the next deploy.
- Package caches: `sudo apt-get clean`.
- Never delete under `/var/lib/hiresense/uploads` by hand: it holds resumes and
  proctoring evidence.

## Backups

"The last good backup finished N hours ago", or "No backup has succeeded yet".
A night that fails also alerts as a failed `hiresense-backup.service`.

```bash
journalctl -u hiresense-backup.service -n 60 -o cat
cat /var/lib/hiresense-backup/status.json
```

The last lines say which step failed:

- "Could not open the backup repository": the bucket's keys were changed or
  revoked, the bucket is gone, or the provider is down. For a new, empty
  bucket, create the repository once with `init` ([Backups](README.md#backups)).
- "Could not connect to the database" or "Could not dump the database":
  `BACKUP_DATABASE_URL` in `/etc/hiresense/backup.env` no longer matches the
  `hiresense_app` password, or Supabase is down. "server version mismatch"
  means `pg_dump` is older than the database: install the matching
  `postgresql-client` ([Install the backup](README.md#install-the-backup)).
- "Row security would hide rows of ...": the access rules of `hiresense_app`
  are missing. Run `run_migration.py --upgrade`
  ([Schema migrations](README.md#schema-migrations)).
- "Some files could not be read": a file changed or vanished during the
  backup, which the next night fixes. If it repeats, the unit lost
  `CAP_DAC_READ_SEARCH`: reinstall `deploy/hiresense-backup.service`.
- "is too old": install restic 0.16 or newer.

Run it again with `sudo systemctl start hiresense-backup.service`; a good run
clears both alerts. If you turn backups off on purpose, also delete
`/var/lib/hiresense-backup/status.json`, or the monitor keeps expecting them.

A failed `hiresense-backup-drill.service` means the latest backup could not be
restored or is incomplete; `journalctl -u hiresense-backup-drill.service -n 40
-o cat` says why. "files the database points at are not in the backup" lists
them: if they are missing from `/var/lib/hiresense/uploads` too, they were lost
before the backup ran, so find out how. Otherwise run a backup, then the drill
again ([RESTORE.md](RESTORE.md#drills)).

## Failed timer job

A unit such as `hiresense-demo-reset.service` failed (backups and the restore
drill are under [Backups](#backups)).

```bash
systemctl status UNIT
journalctl -u UNIT -n 100
```

Fix the cause, then run it again with `sudo systemctl start UNIT`. A successful
run clears the alert; `sudo systemctl reset-failed UNIT` also clears it without
a run. The demo reset starts the API again even when seeding fails.

If `--status` or an alert shows a unit as UNKNOWN ("systemd could not be
asked"), the installed `hiresense-monitor.service` predates its root step that
records unit states: install the current unit and monitor script again
([Install the monitor](README.md#install-the-monitor)).

## Heartbeat

Healthchecks.io stopped hearing from the server. Either the server is down or
unreachable, or the monitor stopped.

- If the site still loads: `systemctl status hiresense-monitor.timer
  hiresense-monitor.service` and `journalctl -u hiresense-monitor.service -n 20`.
  `sudo systemctl start hiresense-monitor.timer` if it was stopped.
- If it does not: open the VPS provider's console, check the server is running,
  and reboot it if it does not answer. Every HireSense service starts at boot.
