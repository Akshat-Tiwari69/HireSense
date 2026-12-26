# Changelog

All notable changes to HireSense are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Work before 1.0.0 was not
versioned; its history is in the merged pull requests.

## [Unreleased]

### Added

- Applying starts with the resume. Once the applicant agrees to the privacy notice,
  their name, email and phone are filled in from it for them to check, and up to
  three open roles that fit are suggested with reasons. An applicant can also let
  the hiring team choose the role. Nothing is stored until the application is sent.
- Every page has its own title, description and link preview. Search engines get
  a `robots.txt`, a sitemap of the open roles and job posting data on each role's
  page. A public demo's made-up roles are kept out of search.
- The application page shows the role's description and required skills.
- Screen readers hear when 5 minutes and 1 minute of an assessment are left, and
  the focus moves to each new question. The browser tests scan every page for
  accessibility problems and complete an assessment with the keyboard alone.
- Each role sets its own assessment: time limit, number and difficulty of
  questions, coding exercise, score weights, recommendation thresholds and
  proctoring. An assessment keeps the settings it was scheduled with, so editing
  a role never changes one that exists. Needs database migration 0006.
- Question banks are attached to roles or sectors, and their assessments take a
  random sample from them, as many questions as the role asks for. An admin
  corrects and approves the questions before a bank goes live, and sees how often
  each one is answered correctly and how long it takes. A bank uploaded earlier
  is used again once it is attached to a role. Needs database migration 0007.
- One permission table (`backend/permissions.py`, shown in `docs/ROLES.md`) decides
  what each staff role may do, for every route and the live video connection. The
  last super admin can no longer be deleted or given another role.
- Staff stay signed in while they work: the session renews itself, an idle one asks
  "Are you still there?" two minutes before it ends, and an ended one returns to
  the sign-in page with the reason. After 12 hours (`STAFF_SESSION_MAX_HOURS`)
  everyone signs in again. Signing out now ends the session on the server too.
  Invalid tokens answer 401 instead of 422. Needs database migration 0008.
- Every list (candidates, staff, jobs, question banks, emails and the proctor's
  sessions) loads a page at a time and is searched, filtered and sorted by the
  server. The address keeps the tab, search and page, so reloading and the back
  button return to them. Email activity reaches past the latest 100.
- Code a candidate has typed but not saved is also kept on the server, so they can
  go on from another device. Drafts are never scored and are removed when the
  assessment is finished. Needs database migration 0009.
- Every AI request goes through one place, with a switch to turn AI off
  (`AI_ENABLED`), an optional monthly cost limit (`AI_MONTHLY_BUDGET_USD`), a model per
  kind of work and a record of tokens, time and estimated cost. Answers must follow a
  fixed structure. `scripts/ai_eval.py` checks a new model against a small set of
  made-up resumes and jobs. Needs database migration 0010.
- The AI no longer sees an applicant's name, contact details, address, age, gender or
  similar when it scores a resume (`AI_BLIND_SCREENING`). Reviewers see how a score was
  made, a low score reads "Needs Review" instead of "Reject", and a role can hide who
  applied until an assessment is scheduled. The privacy notice says what AI does and
  does not decide, so its version changed. Needs database migration 0011.
- A single public job posting no longer includes the job's assessment settings, such as
  the score needed to recommend hiring.
- Applicants get an email that their application arrived, and candidates are reminded a
  day and an hour before an assessment. When mail goes through Resend, its delivery
  reports (`RESEND_WEBHOOK_SECRET`) show interviewers an invitation that bounced, and
  they can correct the address and send a new link. Emails share one layout, have a
  plain-text version everywhere and carry the organization's name and logo (`ORG_NAME`,
  `EMAIL_LOGO_URL`). Needs database migration 0012.
- CodeQL scans every pull request, Dependabot proposes monthly updates, CI tests
  Python 3.12 and 3.13 and shows coverage, and workflow actions are pinned.
- An open page asks the server for its headers every 15 seconds while it is in
  front, so the access log shows how long a visit lasted. No other data is sent.

### Changed

- `database/seed_demo.py --reset` runs only where the environment sets
  `DEMO_MODE=true`, or on a development or test database that is named with
  `--yes-delete-everything`.

- Every AI feature now uses `gpt-6-luna`, OpenAI's replacement for
  `gpt-4o-mini`, which OpenAI shuts down on 2027-01-14. The model is set in one
  place (`OPENAI_MODEL`, default `gpt-6-luna`), the OpenAI library is upgraded
  from 1.12.0 to 2.54.0, and requests use `max_completion_tokens` and
  `reasoning_effort` (`OPENAI_REASONING_EFFORT`, default `none`).

- Caddy takes the visitor's address from Cloudflare's `CF-Connecting-IP` on
  connections from Cloudflare's ranges, so rate limits, audit records and logs
  keep real client addresses when the Cloudflare proxy is on.
- Candidate routes are rate-limited per assessment link instead of per IP, with
  a 300-per-minute ceiling per IP, so candidates sharing a college or office
  network no longer share one allowance (Run code failed for groups of 30).
- The backend runs on ordinary threads instead of eventlet, whose maintainers
  advise against using it, so a slow login or page no longer holds up the others.
  Several workers can now serve the same live proctoring session when `REDIS_URL`
  is set. Restarting the server while sessions are live takes under a second instead
  of 30.
- Live proctoring video uses the browser's own `RTCPeerConnection` instead of
  simple-peer, which nobody maintains.
- Major upgrades: React 19, Vite 8, ESLint 9, sonner 2, lucide-react 1, gunicorn 27,
  Flask-Limiter 4, the Redis client 7 and pytest 9. Building the frontend needs
  Node 22.12 or newer.

### Removed

- The pre-tracking reconciliation script and the `--reconcile` alias.
  `--upgrade` now refuses a database without migration history; adopt one with
  `run_migration.py --upgrade` from commit `07337ac` first.

### Fixed

- The daily demo reset also deletes uploaded files that nothing refers to any more,
  such as a question bank that was never read. The demo's sign-in and application
  pages say that every visitor shares it and that it is wiped once a day.
- The Tab key no longer goes round in circles while a notification is shown.
- Setting `REDIS_URL` no longer crashes the backend at startup, its secrets stay
  out of the log, and requests keep working while Redis is down
  (thanks to [@Danish2711](https://github.com/Danish2711)).
- Without the AI provider, a resume's heading, job title or skill list is no
  longer taken as the candidate's name. When no name is found, staff are asked.
- Low-contrast text, unnamed filters and file inputs, and dialogs that lost the
  keyboard focus when they closed.
- AI-written coding problems reach candidates again: test inputs that the model
  wrote as objects were all dropped, so every problem came from the bank.
- An AI-written coding problem is now run before it is used. Its reference
  solution must pass on the code runner, test cases it disagrees with are
  dropped, and starter code that does not load is rejected.
- AI questions vary between candidates again. Each request draws its own
  subjects, because the new model takes no temperature setting.
- Question banks longer than 12,000 characters are read to the end. Before, the
  rest was silently left out.
- AI enhance keeps the spelling of skills such as AWS and PostgreSQL.
- The AI job matcher treats the resume as untrusted text, so a resume cannot ask
  for its own score.
- The scheduled production health check failed behind the Cloudflare proxy,
  because Cloudflare sends its own `Server` header; it now accepts that header
  on answers that came through Cloudflare.
- Starting an assessment from two tabs at once could store a different question
  set than one tab showed, so its answers were refused or mis-scored. The first
  stored set is kept and served to every start.
- A candidate whose network changes mid-assessment gets the live camera back: the
  newest connection takes over from the dead one, and a refused page tries again.
- The proctor's live view says who it shows and when the candidate has submitted,
  instead of waiting for a camera that will not return.
- A reopened assessment goes on after the last answered question and keeps the count
  of recorded events.
- Proctoring in dim light no longer reports a second face that is not there.
- Hiring and rejecting ask for confirmation, a final decision needs a rationale, and
  staff dashboards pick up each other's changes without a reload.
- "Today" on the proctor's dashboard follows the proctor's own time zone.
- Super admins can edit and delete sectors, and the nightly demo reset removes
  sectors that visitors added.
- Small files show their size in KB instead of "0.00 MB".

### Security

- The reviewer's internal rationale is no longer emailed to the candidate.
- The public demo no longer shows visitors' IP addresses and browsers, or the emails
  of staff who are not demo accounts.
- A refused request shows only messages written for people. Text from Python or a
  library, which could name a file or a query, is logged instead.
- Error output from a coding answer is tidied in one pass. A crafted answer could
  print a line that kept the whole server busy. Removing personal data from error
  reports also takes one pass now, however long the text is.
- pypdf 6.21.4 is replaced by 7.4.2: a crafted PDF could use a lot of memory
  (CVE-2026-150312). Documents are read in a child process with a memory limit,
  so a hostile resume could only fail its own reading.

## [1.0.0] - 2026-12-19

The first versioned release: every issue of the
[v1.0 milestone](https://github.com/Akshat-Tiwari69/HireSense/milestone/1).

### Added

- Versioned, tracked database migrations; readiness holds back a release whose
  migration has not run ([#67](https://github.com/Akshat-Tiwari69/HireSense/issues/67)).
- Applications per job: a person can apply for several roles, and suggested
  roles become separate applications ([#68](https://github.com/Akshat-Tiwari69/HireSense/issues/68)).
- Coding assessments in production, run by a sandboxed code runner
  ([#60](https://github.com/Akshat-Tiwari69/HireSense/issues/60)).
- A pre-start lobby: the assessment timer starts when the candidate starts,
  not when the link opens ([#61](https://github.com/Akshat-Tiwari69/HireSense/issues/61)).
- A code editor with Tab support, syntax highlighting and draft autosave
  ([#75](https://github.com/Akshat-Tiwari69/HireSense/issues/75)).
- Interviewers review the answers and submitted code before deciding
  ([#65](https://github.com/Akshat-Tiwari69/HireSense/issues/65)).
- Proctoring flags and evidence for interviewers, and a proctor's verdict on
  each session ([#66](https://github.com/Akshat-Tiwari69/HireSense/issues/66)).
- Jobs and candidates workspaces for recruiters and sector admins
  ([#70](https://github.com/Akshat-Tiwari69/HireSense/issues/70)).
- Background tasks for AI and document work, and resumes and question banks
  read in a limited child process ([#72](https://github.com/Akshat-Tiwari69/HireSense/issues/72),
  [#73](https://github.com/Akshat-Tiwari69/HireSense/issues/73)).
- Monitoring and email alerts, JSON logs with request ids, and optional error
  tracking without personal data ([#76](https://github.com/Akshat-Tiwari69/HireSense/issues/76),
  [#108](https://github.com/Akshat-Tiwari69/HireSense/issues/108)).
- Encrypted nightly backups of the database and uploads, with a tested
  restore ([#77](https://github.com/Akshat-Tiwari69/HireSense/issues/77)).
- Deploys install the Caddy configuration and smoke-test the public site,
  rolling back on failure ([#78](https://github.com/Akshat-Tiwari69/HireSense/issues/78)).
- A TURN relay option, so live proctoring video works on strict networks, and
  several staff can watch one session ([#74](https://github.com/Akshat-Tiwari69/HireSense/issues/74)).
- Browser tests of the whole hiring flow and PostgreSQL-backed tests in CI,
  with coverage floors ([#79](https://github.com/Akshat-Tiwari69/HireSense/issues/79)).
- An audit trail of every privileged action, with filters for admins
  ([#71](https://github.com/Akshat-Tiwari69/HireSense/issues/71)).
- Consent records, retention periods for screenshots and resumes, and a
  candidate's data export and erasure ([#81](https://github.com/Akshat-Tiwari69/HireSense/issues/81)).
- Staff password reset by email, and changing your own password
  ([#69](https://github.com/Akshat-Tiwari69/HireSense/issues/69)).
- A license file, security policy, contributing guide, issue and pull request
  templates and this changelog ([#80](https://github.com/Akshat-Tiwari69/HireSense/issues/80)).
- Face checks in the candidate's browser (no face, more than one face), and
  copy, cut, paste and window focus events, named in the assessment rules
  ([#117](https://github.com/Akshat-Tiwari69/HireSense/pull/117)).

### Changed

- Invitations show the time in the scheduling interviewer's time zone and in
  UTC, with a calendar file; scheduling no longer assumes India time
  ([#62](https://github.com/Akshat-Tiwari69/HireSense/issues/62)).
- Fuller, shuffled fallback question sets
  ([#63](https://github.com/Akshat-Tiwari69/HireSense/issues/63)).
- The README and the guides in `docs/` describe the code as it is: every API
  route, the deployment and migration steps, each role's work, and the backend
  modules ([#118](https://github.com/Akshat-Tiwari69/HireSense/pull/118)).

### Fixed

- Multiple-choice grading when an option's text is a single letter or digit
  ([#56](https://github.com/Akshat-Tiwari69/HireSense/issues/56)).
- Correct Python solutions that return lists, strings or None
  ([#57](https://github.com/Akshat-Tiwari69/HireSense/issues/57)).
- Abandoned and no-show assessments now close
  ([#59](https://github.com/Akshat-Tiwari69/HireSense/issues/59)).
- Multiple-choice percentages count every assigned question
  ([#64](https://github.com/Akshat-Tiwari69/HireSense/issues/64)).
- A deploy that changed the Caddy site file locked the deploy account out of
  SSH, so later deploys failed; the deploy now keeps its backup in a folder of
  its own ([#119](https://github.com/Akshat-Tiwari69/HireSense/pull/119)).

### Security

- Patched vulnerable dependencies; CI fails on high-severity advisories
  ([#58](https://github.com/Akshat-Tiwari69/HireSense/issues/58)).

### Removed

- Unused Railway files (`Procfile`, `nixpacks.toml`, `runtime.txt`, the
  frontend's `server.mjs`) and the unreferenced scripts that deleted every
  user ([#80](https://github.com/Akshat-Tiwari69/HireSense/issues/80)).

[Unreleased]: https://github.com/Akshat-Tiwari69/HireSense/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/Akshat-Tiwari69/HireSense/releases/tag/v1.0.0
