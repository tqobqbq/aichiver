# Productization Readiness

This document is the current release-readiness contract for WebArchiver. It is
not a roadmap and it is not a success claim. It defines the gates that must be
green before the project can be called productized.

Do not mark the project productized until every gate is green.

## Status Summary

| Target State | Landed Now | Missing / Still To Verify |
|---|---|---|
| `productization-gate` is the release truth and exits 0 only when ready | Gate checks readiness, schema drift, AI provider smoke, config sanitization, and local operator surfaces | Current local blocker remains environment configuration such as a non-placeholder production secret key |
| Schema drift is caught before runtime readiness claims | `schema-drift-check`, final-schema reset path, readiness schema summary, and Make targets are present | Operators still need to run the local reset/migrate path on old pre-squash databases |
| Productization evidence is local and reproducible without GitHub Actions | Local Make/CLI targets cover test, config, readiness, gate, schema checks; live-network and local E2E smokes now live under opt-in integration tests | Current local blocker remains environment configuration such as a non-placeholder production secret key |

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
- outer sandbox provider config is fail-closed; only `WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER=none` is supported today
- sanitized output that does not expose API keys, tokens, passwords, or secrets

## Current Known Blockers

These are environmental blockers, not green status:

- Local PostgreSQL and Python are required; Docker is not part of the supported runtime path.
- PostgreSQL must be running and reachable at `WEBARCHIVER_DATABASE_URL`.
- `alembic upgrade head` must complete against that database.
- `WEBARCHIVER_SECRET_KEY` must be generated and must not be a documented placeholder.
- The Codex config mounted at `CODEX_HOME` must resolve a Responses API provider.
- `WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER` must be unset or `none`; `container` and `bubblewrap` remain future runtime boundaries.
- AI provider live smoke must succeed; quota, token, provider, or network failures keep the project `not_ready`.

## Operator Sequence

For local productization validation:

```bash
make secret
cp .env.example .env.local   # never .env — pydantic auto-loads .env into pytest and breaks readiness-contract tests (see docs/setup-local.md §3)
make local-migrate
make local-bootstrap
make local-gate
```

The local sequence expects PostgreSQL to already be running at `WEBARCHIVER_DATABASE_URL`; `make local-*` targets source `.env.local` themselves. `make local-gate` runs the gate CLI and prints JSON — it does not start `webarchiver serve` (start that separately via `make local-serve` if you need `/health` on `${WEBARCHIVER_HTTP_PORT:-8000}`).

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
