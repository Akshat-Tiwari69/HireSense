# Restoring HireSense from a backup

Each night's backup ([Backups](README.md#backups)) is one restic snapshot that
holds the database dump and the upload folder from the same moment, encrypted
with your `RESTIC_PASSWORD`. This page restores one onto a new server and a new
database after a loss, and describes the drills that prove it works. Read it
once before you need it.

## What you need

- From your password manager: `RESTIC_REPOSITORY`, `RESTIC_PASSWORD` and the
  bucket's keys (`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, plus
  `AWS_DEFAULT_REGION=auto` for Cloudflare R2). Without the password nobody can
  read the backups.
- A server set up as in [README.md](README.md), with the HireSense release you
  want to run deployed at `/opt/hiresense/current`, restic 0.16 or newer, and
  the PostgreSQL client tools (`psql`, `pg_restore`) of the new database's
  major version. The restore checks the versions and says what to change.
- A new, empty database, for example a new Supabase project: its administrator
  URL (`DATABASE_ADMIN_URL`, the `postgres` login through the session pooler,
  with `sslmode=verify-full`) and a new password for the `hiresense_app` login.
  Use the same or a newer PostgreSQL major version than the one backed up. The
  restore refuses a database that already has tables, so it cannot overwrite
  production by mistake.
- The application's settings. `/etc/hiresense/*.env` is not in the backup:
  write `hiresense.env` again from [README.md](README.md), with the new
  database's `DATABASE_URL`. A new `JWT_SECRET_KEY` only signs staff out;
  candidates' assessment links keep working.

## 1. Restore the files

Work as root. `read -rs` keeps each secret off the screen and out of the shell
history:

```bash
sudo -i
export RESTIC_REPOSITORY='s3:https://...'      # from the password manager
export AWS_ACCESS_KEY_ID='...'
read -rs -p 'RESTIC_PASSWORD: ' RESTIC_PASSWORD && echo && export RESTIC_PASSWORD
read -rs -p 'AWS_SECRET_ACCESS_KEY: ' AWS_SECRET_ACCESS_KEY && echo && export AWS_SECRET_ACCESS_KEY
restic snapshots --host hiresense --tag hiresense
restic restore latest --host hiresense --tag hiresense --target /var/tmp/hiresense-restore
```

To go back further, use a snapshot ID from the list instead of `latest`. The
restored copy holds `var/lib/hiresense-backup/work/hiresense-database.dump` and
`var/lib/hiresense/uploads/`. Put the uploads in place for the service account:

```bash
systemctl stop hiresense.service
install -d -m 0700 -o hiresense -g hiresense /var/lib/hiresense/uploads
cp -a /var/tmp/hiresense-restore/var/lib/hiresense/uploads/. /var/lib/hiresense/uploads/
chown -R hiresense:hiresense /var/lib/hiresense/uploads
chmod -R u=rwX,go= /var/lib/hiresense/uploads
```

## 2. Restore the database

From the deployed release, still as root:

```bash
cd /opt/hiresense/current
export APP_ENV=production PYTHONDONTWRITEBYTECODE=1
read -rs -p 'DATABASE_ADMIN_URL (new database): ' DATABASE_ADMIN_URL && echo && export DATABASE_ADMIN_URL
python3 -I deploy/backup/hiresense_backup.py restore-database \
  /var/tmp/hiresense-restore/var/lib/hiresense-backup/work/hiresense-database.dump
```

It loads every table, row, sequence, index and constraint in one transaction,
so it either restores everything or changes nothing. It leaves out the access
rules and grants on purpose: the migration command creates the `hiresense_app`
login with its new password and installs them, exactly as on a fresh install,
then applies any migration newer than the backup:

```bash
read -rs -p 'DATABASE_URL (hiresense_app): ' DATABASE_URL && echo && export DATABASE_URL
.venv/bin/python backend/scripts/run_migration.py --upgrade
.venv/bin/python backend/scripts/run_migration.py --status    # up to date
unset DATABASE_ADMIN_URL DATABASE_URL RESTIC_PASSWORD AWS_SECRET_ACCESS_KEY
```

## 3. Start and check

With the new `DATABASE_URL` in `/etc/hiresense/hiresense.env`:

```bash
systemctl start hiresense.service
curl -s http://127.0.0.1:5000/api/health/ready     # "status": "ready", "schema": "current"
rm -rf /var/tmp/hiresense-restore                   # it holds personal data
```

Sign in as an admin, open a candidate's resume and a proctoring screenshot.
Then point `BACKUP_DATABASE_URL` in `/etc/hiresense/backup.env` at the new
database and run `systemctl start hiresense-backup.service`: backups carry on
in the same repository, under the same retention rules.

## When only part was lost

- **Only the database.** Do step 2 alone. Rows newer than the backup are gone;
  their files stay on disk unused.
- **Only the files.** Restore just the folder with
  `restic restore latest --host hiresense --tag hiresense --target /var/tmp/hiresense-restore --include /var/lib/hiresense/uploads`
  and copy it back as in step 1. Files uploaded after the backup are gone; those
  candidates need to upload again.
- **One file.** `restic dump latest /var/lib/hiresense/uploads/NAME > NAME`.

## Drills

- **Every quarter, automatically.** `hiresense-backup-drill.timer` restores the
  latest backup into a temporary folder on the server and checks it: the dump
  reads back in full with data for every table, and every file the database
  points at is in the restored folder. The copy is deleted afterwards, and a
  failure alerts like any failed job. Run it any time:

  ```bash
  sudo systemctl start hiresense-backup-drill.service
  journalctl -u hiresense-backup-drill.service -n 20 -o cat
  ```

- **Once a year, and after a PostgreSQL major upgrade,** do steps 1 and 2 by
  hand into a scratch Supabase project and a scratch folder (skip the copy into
  `/var/lib/hiresense/uploads`). Compare `--status` and a few counts, such as
  `SELECT count(*) FROM candidates`, with production, then delete the project.
  Add a line to the log below.

## Drill log

| Date | Drill | Result |
| --- | --- | --- |
| 2026-12-15 | Full restore, as in steps 1 to 3, onto a fresh PostgreSQL 16 server and an empty upload folder, from a repository on a local S3 stand-in, before production backups existed (PR #105, issue #77) | All 17 tables (168 rows, compared row by row) and all 16 files identical to the source; the restored site was ready at schema version 5 and served the same 14 candidates, 13 resumes, screenshot and question bank; a new application got the next id; backups then carried on from the restored server into the same repository, and the automatic drill passed with restic 0.16.4 and 0.20.0 |
