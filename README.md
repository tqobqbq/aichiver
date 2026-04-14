# WebArchiver

A Python-first archival crawler for forums, blogs, and personal sites.

## Goals

WebArchiver is a multi-user, PostgreSQL-backed system for:
- archiving pages through multiple capture methods
- iteratively crawling valuable links
- using scripts to persist domain-specific crawl results
- using AI to analyze domains and generate crawler scripts
- supporting authenticated capture through browser-assisted session import

## First-phase scope

The first target site types are:
- forums
- blogs
- personal websites

The current implementation direction prioritizes:
- script-driven crawling and persistence
- iterative URL discovery through `crawl_frontier`
- multi-user workspaces, roles, auditing, and controlled session reuse
- browser extension support for single-page capture and time-window capture
- baseline requests/playwright/post crawler scripts

## Core stack

- Python
- FastAPI
- SQLAlchemy 2.x
- Alembic
- PostgreSQL
- Playwright
- object-storage-backed raw artifact persistence

## Repository layout

- `docs/implementation-plan.md` — current implementation plan
- `docs/architecture.md` — current architecture and runtime split
- `docs/schema.md` — current database design summary
- `docs/plugin.md` — browser extension design
- `docs/security.md` — auth, permissions, session reuse, and compliance
- `docs/rollout.md` — AI/script rollout, review, rollback, and circuit breaking
- `docs/review-decisions.md` — current decision log and deprecated directions
- `docs/crawl-prioritization-research.md` — public-source summary for iterative crawl prioritization
- `docs/crawler-engine.md` — current iterative crawler engine framework
- `docs/script-authoring.md` — how to write hand-written and AI-generated crawler scripts
- `docs/requirements-and-framework.md` — consolidated user requirements and current framework decisions

## Status

The repository now uses a script-driven crawler design with:
- external Python router-based script selection
- GET/POST capture tables
- GET/POST artifact tables
- script trial gating before real DDL
- `script_render(capture_id)` as the render path
- requests/playwright/post baseline scripts
- a first frontier consumer loop
- a growing `ScriptContext` abstraction for script development
