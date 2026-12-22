# HireSense — User Roles & Permissions

This document describes each role in HireSense, what it can do, and how the
roles work together in the hiring pipeline.

---

## Roles at a Glance

| Role | Login | Workspace | Purpose |
|------|-------|-----------|---------|
| **Super Admin** (`super_admin`) | Email + password | Admin Dashboard (`/admin`) | Full system control, including admin accounts |
| **Admin** (`admin`) | Email + password | Admin Dashboard (`/admin`) | Full system management |
| **Sector Admin** (`sector_admin`) | Email + password | Hiring dashboard (`/dashboard`) | Hiring review and job management within one sector |
| **Recruiter** (`recruiter`) | Email + password | Hiring dashboard (`/dashboard`) | Hiring review and job postings within one sector |
| **Interviewer** (`interviewer`) | Email + password | Hiring dashboard (`/dashboard`) | Evaluate assigned candidates and make hiring decisions |
| **Proctor** (`proctor`) | Email + password | Proctor Dashboard (`/proctor`) | Monitor live assessments |
| **Candidate** | None (token link) | Assessment page (`/assessment`) | Apply and take the assessment |

`sector_admin` and `recruiter` accounts must have a `sector_id`; the database
enforces this. What each role may do is one table in `backend/permissions.py`;
see [Permission Matrix](#permission-matrix).

`admin` is a role of its own, not another name for `super_admin`. It can do
everything a super admin can except create, edit or delete `admin` and
`super_admin` accounts.

Each workspace is limited to its own roles. Admins use the Admin Dashboard only;
the hiring dashboard is for interviewers, recruiters, and sector admins; the
Proctor Dashboard is for proctors only.

Every staff member can change their own password from **Change password** in
their workspace, which signs out their other sessions, and reset a forgotten
one with **Forgot password?** on the sign-in page. The reset link is emailed,
works once and expires; the public demo turns resets off.

---

## 🔴 Admin and Super Admin

Admins manage users, candidates, job postings, and content, and see
system-wide analytics and logs.

### User Management (Users tab)
- View, create, edit, and delete staff accounts
- Only a super admin can create, edit, or delete `admin` and `super_admin` accounts
- The last super admin cannot be deleted or given another role

### Candidate Management (Candidates tab)
- View all candidates with AI analysis, match scores, and status. Each row is
  one application: a person who applies for two roles appears twice
- Edit candidate details and delete candidates with their related data
- Reset a candidate's status back to "Applied"
- **Absence of Details** tab: find candidates missing key information
- **Privacy:** see what a candidate agreed to and when, export everything
  stored about them, or erase it. Erasure keeps only an anonymous audit record

### Job Postings and Sectors (Job Postings tab)
- Create, edit, and delete job postings (skills, experience range, work mode,
  employment type, salary range, closing date)
- Use **AI Enhance** to rewrite a job description and suggest skills
- Create, edit, and delete sectors

### Bulk Resume Upload (Bulk Upload tab)
- Upload a ZIP archive (up to 100 PDF/DOCX resumes) for a selected job posting
- The resumes are read in a limited child process and scored as a background
  task; the tab follows its progress
- Results show match scores, AI recommendations, missing details, duplicates, and errors

### Custom Question Bank (Question Bank tab)
- Upload PDF/DOCX files of questions; AI extracts the questions as a background task
- Review the questions: correct the text, options and answer key, and delete or
  add questions. A new bank stays inactive until it is approved
- Attach a bank to roles or to every role in a sector. Their new assessments take
  a random sample from it; the role's settings say how many of the questions
- See how often each question was given and answered correctly, and how long it took
- Toggle question banks active/inactive, or delete them

### Analytics, Email Logs, Audit Trail, and Tasks
- **Analytics:** candidate, assessment, and score statistics
- **Email Logs:** every email sent, with recipient, time, and delivery status.
  Bounces appear when mail goes through Resend with its webhook set up
- **Audit Trail:** every privileged action (who, what, which record, when, and
  what changed), filtered by person, action, record and date, with paging
- **Background tasks:** the AI and document work in progress or failed

Production configuration is not editable in the application. It is changed
through the host's secret file (see [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)).

---

## 🟢 Interviewer, Recruiter, and Sector Admin (Hiring Review)

These three roles share the hiring dashboard at `/dashboard`. Interviewers see
the candidates assigned to them; recruiters and sector admins see candidates in
their sector (and candidates in no sector), and have **Candidates** and **Jobs**
tabs.

### Candidate Review
- View candidates with AI match score, parsed skills, experience, and education
- Read the AI pros/cons analysis and recommendation
- Search, filter by status, and filter by match score
- Download the original resume (PDF/DOCX)
- Dashboard metrics: total candidates, high match, scheduled, completed, hired

### Fair screening
- **How the score was made** on a candidate lists the required skills found and
  missing, the experience gap and the AI's reason. A score never rejects anyone
- A role with **Blind review** shows `Candidate #<id>` without contact details or
  the resume until an assessment is scheduled

### Assessment Scheduling
- Schedule an assessment at a date and time in your own time zone
- Choose **Technical** (MCQ + Coding + Work style) or **Non-Technical**
  (MCQ + Work style). Technical assessments need the code runner
- Every assessment gets a full, shuffled question set, tailored by AI to the
  candidate's resume and the job when AI is available
- The candidate receives an email with a unique assessment link, the time in
  the scheduler's time zone and in UTC, and a calendar file
- Candidates are reminded a day and an hour before the start
- **Invitation not delivered** on a candidate means the email came back: choose
  **Fix email** to correct the address and send a new link

### Live Monitoring
- Open **Monitor** on a candidate with an assessment to watch the live
  proctoring video. Several staff can watch at once

### Decisions
- **Reject** a candidate with an optional reason; a rejection email is sent
- Review assessment results: section scores (MCQ, coding if technical, work
  style), overall score, and the automated recommendation
- Read the answers behind them: each question with the candidate's answer and
  the correct one, each scenario, and the submitted code with every test
  result, hidden tests included
- See the **integrity summary**: events by severity and type, a timeline,
  screenshots, and the proctor's verdict. It informs the decision and never
  changes a score
- Record a final **Hire** or **No-Hire** decision with rationale and next
  steps; the candidate receives a decision email

### Jobs and Role Suggestions (Recruiter and Sector Admin)
- Create, edit, and delete job postings in their sector from the **Jobs** tab
  (sectors and AI rewriting stay with admins)
- Review AI role suggestions in a candidate's details. Confirming a suggestion
  for another role creates a separate application for it

---

## 🟡 Proctor

The proctor monitors assessments in real time.

### Assessment Monitoring
- **Scheduled**, **Active**, and **Completed** assessment lists
- Claim an unassigned assessment to proctor it
- The dashboard refreshes every 30 seconds while the tab is visible

### Live Proctoring
- Watch the candidate's camera through WebRTC, alongside other staff
- See whether the candidate's stream is connected

### Violation Review
- View every violation recorded for an assessment, with type, description,
  severity, time, and screenshot evidence where captured
- Violations are detected and reported by the candidate's browser:
  - **Tab hidden**: the candidate switched tabs or minimised the window
  - **Window focus lost**: the candidate moved focus to another window
  - **Copy, cut, or paste** inside the assessment, with where it happened and
    the text length (never the text); a paste says whether the text was copied
    on the assessment page
  - **No face visible**: no face on camera for several seconds
  - **More than one face**: someone else is in frame
  - **Face checks unavailable**: the candidate's browser could not run them
  - **Camera interrupted**: the camera stream stopped

### Session Verdict
- After the session ends, the assigned proctor records **Clear**,
  **Review needed** or **Integrity concern**, with a note
- It can change until the hiring decision; every change is in the audit trail

### Dashboard Summary
- Scheduled assessments (upcoming today)
- Active sessions
- Assessments completed today
- Violation events today

---

## 🔵 Candidate

Candidates do not have an account. They apply from the public job listings and
take the assessment through an emailed, time-limited link.

### Application
- Browse open roles at `/jobs` and apply at `/apply/:jobId`
- Upload a PDF or DOCX resume (max 10 MB) with name, email, and optional phone,
  and agree to the privacy notice (`/privacy`); the agreement is recorded
- The resume is parsed and scored against the job; the candidate only sees a
  confirmation, while the AI review is visible to hiring staff

### Assessment Access
- The assessment link carries its token in the URL fragment (`#token=…`)
- Opening the link shows a lobby: the rules, the sections, and a camera check
  for proctored assessments. The timer starts only when the candidate accepts
  the rules and selects **Start assessment**
- The assessment can only be started within ±30 minutes of the scheduled time.
  One that is never finished closes on its own when its time runs out

### Taking the Assessment
- **Knowledge section:** multiple-choice questions for the role
- **Practical exercise** (technical roles only): a code editor (CodeMirror 6,
  with syntax highlighting and Tab support) for Python or JavaScript; runs go
  through the sandboxed code runner, and unsaved code is kept on the device
- **Work style section:** scenario-based questions on behavioural traits
- Answers are saved as the candidate goes, and time is synced with the server

### Proctoring During the Assessment
- Camera access for live video monitoring
- Browser monitoring for tab switches, window focus loss, and copy/paste
- Face checks in the candidate's browser (no face, more than one face); only
  the event and its snapshot are sent
- Each event is recorded for staff to review; none ends the assessment. The
  lobby lists every check before the candidate agrees

### Scoring
- Technical score: 60% MCQ + 40% coding, or MCQ alone without a coding exercise
- Overall score: 70% technical + 30% psychometric
- Each role can change these weights, the recommendation thresholds, the time
  limit, the number of questions and whether the assessment is proctored
- The system produces an automated recommendation; the hiring reviewer makes
  the final decision, which is emailed to the candidate

---

## Role Comparison Matrix

| Feature | Admin / Super Admin | Interviewer | Recruiter / Sector Admin | Proctor | Candidate |
|---------|:-----:|:-----:|:-----:|:-----:|:-----:|
| Login with email/password | ✅ | ✅ | ✅ | ✅ | ❌ |
| Manage staff users | ✅ | ❌ | ❌ | ❌ | ❌ |
| View candidates | ✅ all | ✅ assigned | ✅ own sector | ❌ | ❌ |
| Export or erase a candidate's data | ✅ | ❌ | ❌ | ❌ | ❌ |
| Submit an application | ❌ | ❌ | ❌ | ❌ | ✅ |
| Bulk upload resumes (ZIP) | ✅ | ❌ | ❌ | ❌ | ❌ |
| Manage job postings | ✅ | ❌ | ✅ own sector | ❌ | ❌ |
| Manage sectors | ✅ | ❌ | ❌ | ❌ | ❌ |
| Schedule assessments | ❌ | ✅ | ✅ | ❌ | ❌ |
| Make hiring decisions | ❌ | ✅ | ✅ | ❌ | ❌ |
| Watch live assessments | ❌ | ✅ | ✅ | ✅ | ❌ |
| Review integrity events | ❌ | ✅ in their reviews | ✅ in their reviews | ✅ | ❌ |
| Record a session verdict | ❌ | ❌ | ❌ | ✅ assigned | ❌ |
| Take assessments | ❌ | ❌ | ❌ | ❌ | ✅ |
| Analytics | ✅ | ❌ | ❌ | Dashboard summary | ❌ |
| Question banks | ✅ | ❌ | ❌ | ❌ | ❌ |
| Email logs | ✅ | ❌ | ❌ | ❌ | ❌ |
| Audit trail | ✅ | ❌ | ❌ | ❌ | ❌ |
| Change own password | ✅ | ✅ | ✅ | ✅ | ❌ |

---

## Permission Matrix

Every staff route and the live video connection check one of these permissions.
The table is a copy of `backend/permissions.py`, and a test fails when they
differ. Recruiters and sector admins only reach records in their own sector,
interviewers and proctors only the assessments assigned to them.

| Permission | Allows | `super_admin` | `admin` | `sector_admin` | `recruiter` | `interviewer` | `proctor` |
|---|---|:-:|:-:|:-:|:-:|:-:|:-:|
| `users:manage` | View, create, edit and delete staff accounts | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `admins:manage` | Create, edit and delete admin and super admin accounts | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| `candidates:manage` | List, edit, delete and reset every candidate | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `candidates:privacy` | See, export and erase a candidate's personal data | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `candidates:import` | Bulk upload resumes | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `candidates:review` | Review candidates, their resumes and results | ❌ | ❌ | ✅ | ✅ | ✅ | ❌ |
| `candidates:decide` | Reject a candidate or record the hiring decision | ❌ | ❌ | ✅ | ✅ | ✅ | ❌ |
| `assessments:schedule` | Schedule, move, cancel and resend assessments | ❌ | ❌ | ✅ | ✅ | ✅ | ❌ |
| `jobs:write` | Create, edit and delete job postings; see drafts and closed ones | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ |
| `jobs:enhance` | Rewrite a job description with AI | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `matches:review` | Run and review candidate and job matches | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ |
| `sectors:write` | Create, edit and delete sectors | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `question_banks:manage` | Upload, review, attach and delete question banks | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `proctoring:view` | See proctoring lists, events, screenshots and statistics | ❌ | ❌ | ❌ | ❌ | ❌ | ✅ |
| `proctoring:record` | Claim an assessment and record its verdict | ❌ | ❌ | ❌ | ❌ | ❌ | ✅ |
| `proctoring:watch` | Watch the live video of an assigned assessment | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| `proctoring:watch_any` | Watch the live video of any assessment | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `analytics:view` | See analytics and database statistics | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `email_logs:view` | See the email log | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `audit:view` | See the audit trail | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `tasks:manage` | See and retry every background task | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |

---

## Seed Accounts

`database/seed_users.py` creates these accounts:

| Role | Email | Password source |
|------|-------|-----------------|
| Admin | `admin@hiresense.com` | `SEED_ADMIN_PASSWORD` or a generated initial password |
| Interviewer | `interviewer@hiresense.com` | `SEED_INTERVIEWER_PASSWORD` or a generated initial password |
| Proctor | `proctor@hiresense.com` | `SEED_PROCTOR_PASSWORD` or a generated initial password |

The seed script has no fixed default passwords. Generated passwords are shown
once at seed time; store them in a password manager and rotate them before
production use. Never commit seed passwords to the repository.

With `DEMO_MODE=true`, `database/seed_demo.py` adds separate demo accounts and
`/login` offers one-click Admin, Interviewer, Proctor, and Recruiter sign-in
(see [deploy/README.md](../deploy/README.md)). Demo accounts cannot change or
reset their passwords.
