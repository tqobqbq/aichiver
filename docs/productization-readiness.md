# Productization Readiness

This document is the current release-readiness contract for WebArchiver. It is
not a roadmap and it is not a success claim. It defines the gates that must be
green before the project can be called productized.

Do not mark the project productized until every gate is green.

## Required Gates

Run these commands from the repository root:

```bash
python3 -m pytest -q
python3 -m webarchiver.main print-config
python3 -m webarchiver.main productization-gate
```

Equivalent Make targets:

```bash
make productize
make test
make gate
```

`productization-gate` must return `status: "ready"` and exit with code 0.

## What The Gate Covers

- Python package import and unit contracts through `python3 -m pytest -q`
- local Python configuration resolution through `python3 -m webarchiver.main print-config`
- PostgreSQL connectivity through the readiness snapshot
- database migration readiness through the operator startup path
- configured non-placeholder `WEBARCHIVER_SECRET_KEY`
- AI provider config resolution from Codex-compatible configuration
- AI provider live smoke through the page-summary path
- sanitized output that does not expose API keys, tokens, passwords, or secrets

## Current Known Blockers

These are environmental blockers, not green status:

- Local PostgreSQL and Python are required; Docker is not part of the supported runtime path.
- PostgreSQL must be running and reachable at `WEBARCHIVER_DATABASE_URL`.
- `alembic upgrade head` must complete against that database.
- `WEBARCHIVER_SECRET_KEY` must be generated and must not be a documented placeholder.
- The Codex config mounted at `CODEX_HOME` must resolve a Responses API provider.
- AI provider live smoke must succeed; quota, token, provider, or network failures keep the project `not_ready`.

## Operator Sequence

For local productization validation:

```bash
make secret
cp .env.example .env
make local-migrate
make local-bootstrap
make local-gate
```

The local sequence expects PostgreSQL to already be running at `WEBARCHIVER_DATABASE_URL`, runs migrations, starts
`webarchiver serve`, and exposes `/health` on `${WEBARCHIVER_HTTP_PORT:-8000}`.

## No GitHub Actions Workflows

The repository owner explicitly forbids `.github/workflows/*.yml` files. The
productization gate is run locally, not in GitHub Actions.

- Run the gate locally via `make test`, `make productize`, or
  `python3 -m pytest -q`.
- Any contributor or tool that adds a GitHub Actions workflow must revert the
  change; do not recreate the `.github/` directory.
- This policy is enforced by
  `test_repository_does_not_define_github_actions_workflows` in
  `tests/unit/test_deployment_assets.py`.
