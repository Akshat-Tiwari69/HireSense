# Security policy

## Reporting a vulnerability

Please report security problems privately, never in a public issue, pull
request or discussion.

Use GitHub's private reporting: open the repository's **Security** tab and
choose **Report a vulnerability**
([direct link](https://github.com/Akshat-Tiwari69/HireSense/security/advisories/new)).
Only the maintainers see the report, and we can discuss and fix it with you
there. If that button is missing, open an issue that asks the maintainers for
a private contact, with no details of the problem, and we will reach you.

Include what you found, the steps or requests that show it, what an attacker
could do with it, and the commit or page you tested. We answer on the report,
agree a fix and a disclosure date with you, and credit you in the published
advisory unless you would rather not be named.

## Supported versions

Fixes go to `main`, which is what production runs, and to the latest release.
Older releases are not patched.

## Testing against the public demo

The public demo is a sandbox. It runs with `DEMO_MODE=true`: every visitor can
sign in as a demo staff account, its data is made up, no email leaves it, and
it is reset every night. Staff access there is by design, not a vulnerability.

Do not run load or denial-of-service tests, high-rate automated scanners, or
social engineering against the demo or its maintainers. Run those against your
own copy instead ([docs/SETUP.md](../docs/SETUP.md) sets one up).

## Repository settings

These are switched on by an administrator under **Settings**, not by a file here:

- **Advanced Security**: secret scanning, push protection, Dependabot alerts and
  Dependabot security updates.
- **Branches**, the rule for `main`: require the `backend (3.12)`,
  `backend (3.13)`, `frontend`, `e2e` and `Analyze` checks to pass.

## Scope

In scope: the code and configuration in this repository (backend, frontend,
database migrations and the `deploy/` scripts). Services HireSense connects to,
such as the database host, the email provider or the AI provider, belong to
their owners: report problems in them to those owners.
