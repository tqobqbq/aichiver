# Requirements and Framework Overview

This document records two things together:

1. the user's product and engineering requirements for WebArchiver
2. the current framework decisions already implemented in the repository

It is intended as the fastest single-file orientation point for future work.

## User Requirements

The user wants a Python-first project similar in spirit to the Wayback Machine, but with a stronger script-driven crawler architecture and AI-assisted specialization.

## Core product goals

The system should:
- archive websites with PostgreSQL as the main database
- support multiple ways of obtaining website data
- iteratively crawl valuable new URLs
- use AI to analyze already-crawled pages and generate specialized crawler scripts
- let generated scripts gradually become trusted after trial runs and human review
- allow users to inspect captured pages through a script-rendered view that approximates the original page

## Target site types (current priority)

The first-phase priority site types are:
- forums
- blogs
- personal websites

## Data acquisition methods

The required acquisition methods include:
- Python requests/httpx style capture
- Playwright-based capture
- browser extension single-page capture
- browser extension time-window capture

## AI-generated script role

AI is not only used for summary or extraction. It is used to generate crawler scripts.

The intended flow is:
- crawl pages first
- let AI inspect what has been crawled
- generate a new domain-specific script
- store and register that script
- optionally route the script to an apex domain
- let the script run in trial mode first
- only allow real schema changes after repeated successful self-validation and human review

## Render requirements

The user explicitly decided:
- there is only one render surface: `script_render(capture_id)`
- there is no separate archive replay product surface
- `script_render` should approximate the original page as much as practical
- `script_render` must only use stored data and must not fetch the live web

## Artifact/storage rules

The user explicitly decided:
- raw response is preserved by default
- repeated framework suppression is mainly an AI script concern, not a reason to drop archival evidence
- GET captures use GET artifacts for response payloads
- POST captures use POST artifacts for request payloads and GET artifacts for response payloads
- artifact reuse is keyed by `(size, hash)`

## Domain and URL model

The user explicitly decided:
- keep two domain tables:
  - `apex_domains`
  - `full_domains`
- `full_domains` points to `apex_domains`
- `full_domains.subdomain` is `NULL` for apex domains
- use one `urls` table
- URL identity is based on:
  - `full_domain_id`
  - `scheme_code`
  - `method_code`
  - `path`
- `path` includes query and excludes fragment

## Script and routing model

The user explicitly decided:
- routing should not be done by script code itself
- routing is handled by one dedicated external Python router file
- scripts are registered in a minimal registry table
- generated scripts can be wired into routing automatically

## Script registry and trust model

The user explicitly decided:
- `crawler_scripts` stays minimal
- trial history goes to a separate `script_trials` table
- scripts start in simulate mode for DDL
- real DDL only becomes allowed after:
  - at least 10 successful self-validated trial runs
  - human review metadata

## Queue and scheduling model

The user explicitly decided:
- keep `crawl_frontier`
- let scripts discover new URLs and enqueue them
- keep evolving the system toward an iterative crawler inspired by search-engine crawl-budget ideas

# Current Framework Decisions in Code

The current codebase implements the following framework.

## Core architecture

The repository uses a script-driven crawler design:
- external router file chooses a script
- a selected script performs crawling and persistence
- the main program records trials and enforces review/DDl gates
- rendering happens through `script_render(capture_id)`
- `crawl_frontier` stores the iterative queue state

The script package is the primary capability boundary. Platform scheduler/frontier features are shared infrastructure that packages may use; they are not intended to replace trusted package-owned crawl policy. Trial packages receive isolated staging contexts until reviewed, while active packages can write formal package-owned state.

## Current tables in the codebase

### Identity and workspace
- `users`
- `workspaces`
- `workspace_members`
- `plan_limits`
- `access_tokens`
- `audit_logs`

### Codebooks
- `scheme_codes`
- `request_method_codes`
- `content_type_codes`

### Domains and URLs
- `apex_domains`
- `full_domains`
- `urls`

### Scripts and gating
- `crawler_scripts`
- `script_trials`

### Captures and artifacts
- `get_artifacts`
- `post_artifacts`
- `get_captures`
- `post_captures`

### Iteration state
- `crawl_jobs`
- `crawl_frontier`

### Session/browser support
- `browser_sessions`
- `browser_session_events`
- `session_credentials`

## Main runtime pieces already present

### Script execution
- external router file in `scripts/router.py`
- dynamic script loading
- baseline GET script base
- baseline POST script base
- `ScriptContext`
- capture execution service
- direct execution by routed script or by explicit `script_id`
- `script_render(capture_id)` pipeline

### Baseline and specialized scripts currently present
- `scripts/domain/example_com.py`
- `scripts/domain/requests_baseline.py`
- `scripts/domain/playwright_baseline.py`
- `scripts/domain/post_baseline.py`

### Workflow and review support
- script review API
- DDL enable API
- script template generation API
- generated script creation API
- script trial batch API
- generated script workflow
- generated script preview API
- generated script diff API
- review dashboard API

### Observability / operations
- router map API
- router preview/register API
- apex-domain health API
- domain capture cross-view API
- frontier list/run-next/retry API
- frontier diagnose API
- executions recent API
- executions frontier trace API
- executions capture trace API
- system overview API
- operator quickstart documentation

### Queue and scheduler support
- frontier consumer loop
- apex-domain cooldown state
- simple budget score
- retry backoff on failures
- apex-domain fairness during selection

## Current behavioral rules in code

### GET baseline scripts
Current GET baseline scripts:
- do not modify schema tables
- store raw response as artifact
- treat all `href` and `src` values in HTML as discovered URLs
- write discovered URLs into `crawl_frontier`
- render directly from stored raw response artifact

### POST baseline scripts
Current POST baseline scripts:
- do not modify schema tables
- store request payload in `post_artifacts`
- store response payload in `get_artifacts`
- discover `href` and `src` from HTML response
- render from stored response artifact

### Playwright baseline
Current Playwright baseline:
- prefers a real Playwright transport when available
- falls back to requests if Playwright is unavailable
- still preserves the same raw-response artifact contract
- records browser-response metadata and resource URL hints

### Frontier runner
Current frontier runner:
- respects `next_eligible_at`
- prefers `should_render`
- uses `suggested_priority`
- avoids selecting domains still under cooldown
- applies apex-domain cooldown/backoff
- updates queue item status across queued/claimed/fetched/failed
- records a simple form of apex-domain fairness in selection order

### Domain budget/cooldown
Current domain budget logic:
- records domain success/failure counts
- stores `cooldown_until` on `apex_domains`
- derives cooldown from a simple budget score heuristic
- is intentionally a first-pass host budget rather than a finished crawl formula

## Current AI generation behavior

The AI generation path currently:
- analyzes sample URLs for patterns such as thread/article/tag/archive
- chooses a script name
- writes a generated script file into `scripts/generated/`
- can register that script in `crawler_scripts`
- can optionally wire the script into `scripts/router.py`
- can optionally trial-run the generated script against provided URLs
- returns generation analysis, generated logic hints, router registration state, and trial summaries

Generated scripts already support more than a blank shell. They can include:
- domain-specific discovery bias
- custom render label
- stronger URL-priority hints derived from sample analysis

## Current documentation map

For deeper detail, use these docs:
- `docs/architecture.md` — current architecture
- `docs/schema.md` — current schema summary
- `docs/crawler-engine.md` — iterative crawler framework
- `docs/script-authoring.md` — how to write scripts
- `docs/operator-quickstart.md` — operator-facing workflow summary
- `docs/review-decisions.md` — decisions and deprecated directions
- `docs/crawl-prioritization-research.md` — public-source crawl-budget research

## Practical summary

The project is no longer a generic extractor-oriented archive scaffold.
It is now a script-driven iterative crawler platform with:
- a thin main program
- a strong script execution model
- gated schema evolution
- reusable capture artifacts
- a queue for iterative crawling
- baseline scripts and generated scripts coexisting
- observability APIs for router/domain/frontier/execution state

## Current recommended next steps

The next highest-value directions are:
- generate more specialized scripts from richer page samples
- improve trial/review ergonomics and audit views
- strengthen host/apex-domain crawl budgeting beyond the current simple score
- expand transport realism for Playwright capture
- keep reducing remaining duplication between domain-specific scripts and baselines
