# Contributing to HireSense

Thank you for helping. This guide covers how a change gets from an idea to
production.

## Before you start

- Open an issue first for anything bigger than a small fix, using the bug or
  feature template, so the change can be agreed before you build it.
- Security problems go through the [security policy](SECURITY.md), never an
  issue.
- [docs/SETUP.md](../docs/SETUP.md) sets up a local copy.

## Making a change

1. Branch from `main`. Every merge to `main` deploys to production, so `main`
   must always be releasable.
2. Keep one change per pull request, and name the issue it closes
   (`Fixes #123`).
3. Add or update tests with the change:
   - backend: `cd backend && pytest && ruff check .`. The database-backed
     tests run when `HIRESENSE_TEST_DATABASE_URL` and
     `HIRESENSE_TEST_APP_DATABASE_URL` point at a disposable database whose
     name ends in `_test` or `_ci`.
   - frontend: `cd frontend && npm run check` (lint, unused-code check, tests
     with coverage floors and the production build).
   - browser tests: [e2e/README.md](../e2e/README.md).
4. A schema change is a new numbered migration in `database/migrations/`
   ([deploy/README.md](../deploy/README.md), "Schema migrations"). Never edit a
   migration that has been applied. Say in the pull request that it needs one:
   an administrator runs it on the server before the merge.
5. A new setting goes in `backend/.env.example`, and in `deploy/README.md` when
   production needs it.
6. Never commit secrets, `.env` files or real candidate data. Tests use made-up
   people and reserved domains such as `example.com` and `.invalid`.

## Pull requests

CI runs the backend tests with coverage floors on Python 3.12 and 3.13, the
frontend checks, the browser tests against PostgreSQL, a dependency audit and
CodeQL. All of them must
pass, and `main` needs one approving review. The pull request template asks
what changed, how you tested it, and anything an administrator must do on the
server; fill it in, because the merge deploys at once.

Add a line for anything people will notice under **Unreleased** in
[CHANGELOG.md](../CHANGELOG.md).

Workflow actions are pinned to a commit, with the version in a comment.
Dependabot opens one pull request a month with every minor and patch update, and
separate ones for security fixes; review them like any other change, because
their merge deploys too. Major upgrades are done by hand: `npm outdated` and
`pip list --outdated` show them.

## Releasing

Versions follow [Semantic Versioning](https://semver.org/).

1. In a pull request, move the **Unreleased** entries of `CHANGELOG.md` under
   a new heading, `## [X.Y.Z] - YYYY-MM-DD`, and update the links at the end.
2. Merge it and wait for the deploy, including its public smoke test, to pass.
3. Tag the merged commit and push the tag:
   `git tag -a vX.Y.Z -m "HireSense X.Y.Z" <commit> && git push origin vX.Y.Z`.
4. Publish a GitHub release from the tag. Its notes are that version's
   changelog section, plus links to the
   [case study](https://tiwaribabu.in/projects/hiresense) and the
   [live demo](https://hiresense.tiwaribabu.in).
