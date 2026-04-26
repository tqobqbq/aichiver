# Operator Quickstart

This document is the shortest path for a human operator to understand and use the current WebArchiver system.

## What the system is

WebArchiver is currently a script-driven crawler system.

The main program:
- routes URLs to scripts
- records trial and review state
- manages queue and observability APIs

Scripts:
- perform crawling
- persist captures and artifacts
- discover new URLs
- render stored captures

## The most important tables

- `crawler_scripts`
- `script_trials`
- `apex_domains`
- `full_domains`
- `urls`
- `get_captures`
- `post_captures`
- `get_artifacts`
- `post_artifacts`
- `crawl_frontier`

## Main operator flows

### Route package trial staging
Unconfirmed route packages can run against routed URLs up to `max_trial_urls`. Trial executions write into a fail-closed trial schema, not formal production tables, and successful trial captures are returned as `trial_captured` evidence rather than production URL or domain success. Trial failures return `trial_failed` evidence without incrementing production failure counters. Once the package is promoted, the trial schema is promoted and URLs blocked by `blocked_trial_quota` are released.

## Optional Trial DB Role Isolation

For unreviewed route-package trials, create a restricted PostgreSQL role outside Alembic:

```sql
CREATE ROLE webarchiver_trial LOGIN PASSWORD 'replace-with-a-secret';
GRANT CONNECT ON DATABASE webarchiver TO webarchiver_trial;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

Configure the application:

```bash
WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true
WEBARCHIVER_TRIAL_DATABASE_URL=postgresql+psycopg://webarchiver_trial:replace-with-a-secret@localhost:5432/webarchiver
WEBARCHIVER_TRIAL_DB_ROLE_NAME=webarchiver_trial
```

The control-plane database role creates trial schemas and grants per-schema access to `WEBARCHIVER_TRIAL_DB_ROLE_NAME`. Do not grant this role write privileges on `public`. In environments with existing default or inherited privileges, verify the trial role cannot create or write objects in `public` before enabling this mode.

### 1. Generate a script
Use the generated script API to:
- analyze samples
- write a script into `scripts/generated/`
- register it
- optionally route it to an apex domain
- optionally trial-run it

### 2. Inspect a generated script
Use the generated script preview API to see:
- file path
- mapped domains
- source code
- logic summary

### 3. Review a script
Use script APIs to inspect:
- trial summary
- recent trials
- mapped domains
- whether DDL can be enabled

### 4. Approve and enable DDL
A script can enable real DDL only after:
- 10 successful validated trials
- human review metadata

### 5. Observe the queue
Use frontier APIs to:
- list current queue items
- diagnose one queue item
- run the next eligible item
- retry a failed item

### 6. Observe domain pacing
Use domain APIs to inspect:
- success/failure counts
- cooldown
- budget score
- recent captures for a domain

## Useful APIs

### Scripts
- `GET /api/scripts`
- `GET /api/scripts/{id}/trials`
- `GET /api/scripts/{id}/summary`
- `POST /api/scripts/{id}/review`
- `POST /api/scripts/{id}/enable-ddl`
- `POST /api/scripts/{id}/trial-batch`

### Generated scripts
- `POST /api/generated-scripts`
- `GET /api/generated-scripts`
- `GET /api/generated-scripts/{name}/preview`
- `GET /api/generated-scripts/{name}/diff/{other}`

### Router
- `GET /api/router`
- `GET /api/router/preview/{apex_domain}`
- `POST /api/router/register`

### Domains
- `GET /api/domains`
- `GET /api/domains/{id}/budget`
- `GET /api/domains/{id}/captures`

### Captures and queue
- `GET /api/captures`
- `GET /api/captures/{kind}/{id}`
- `GET /api/captures/{kind}/{id}/render`
- `GET /api/frontier`
- `GET /api/frontier/{id}/diagnose`
- `POST /api/frontier/run-next`
- `POST /api/frontier/{id}/retry`
- `GET /api/executions/recent`
- `GET /api/executions/frontier-trace`
- `GET /api/executions/trace/{kind}/{id}`
- `GET /api/overview`

## Current baseline scripts

- `example_com.py`
- `requests_baseline.py`
- `playwright_baseline.py`
- `post_baseline.py`

## Practical operator sequence

1. create or generate a script
2. inspect preview and summary
3. trial-run a batch of URLs
4. review recent trials
5. route the script to an apex domain
6. enable DDL only after the gate passes
7. monitor frontier, executions, and domain cooldown
