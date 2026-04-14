# Schema Overview

## Identity and authorization

### users
- id
- email
- username
- password_hash
- status
- level
- created_at

### workspaces
- id
- name
- status
- created_by
- created_at

### workspace_members
- workspace_id
- user_id
- role
- joined_at

### plan_limits
Per-level or per-workspace limits such as concurrency, crawl limits, storage limits, AI usage, and feature flags.

### api_tokens / plugin_tokens
Hashed tokens with owner user, workspace, expiry, and revoke state.

### audit_logs
Important state transitions and sensitive operations.

## Codebooks

### scheme_codes
Persistent integer mapping for schemes such as `http`, `https`, or future variants.

### request_method_codes
Persistent integer mapping for request methods such as `get` and `post`.

### content_type_codes
Persistent integer mapping for content types. Scripts may use the global codebook helpers directly.

## Domains and URLs

### apex_domains
Top-level domain registry used for aggregate crawl statistics and future domain-level policy.

### full_domains
A full-domain table that points to `apex_domains` and stores only the subdomain string. Apex domains use `NULL` subdomain.

### urls
One unified URL table. Uniqueness is based on:
- full_domain_id
- scheme_code
- method_code
- path (including query, excluding fragment)

This means URL identity is method-aware and scheme-aware in one table.

## Script registry

### crawler_scripts
Minimal script registry. Stores only:
- id
- script_path
- status
- reviewed_by
- reviewer_at
- is_active
- created_at

### script_trials
Stores trial execution results for scripts, including:
- capture_kind
- capture_id
- ddl_mode (`simulate` or `enabled`)
- success
- self_validation_passed
- validation_report_json

This supports the rule that real DDL is only allowed after repeated successful self-validated trials plus human confirmation.

## Artifacts

### get_artifacts
Stores response artifacts. Indexed by `(size_bytes, content_hash)` for reuse.

### post_artifacts
Stores POST request-body artifacts. Also indexed by `(size_bytes, content_hash)`.

## Captures

### get_captures
GET capture rows. Each row points to:
- url_id
- script_id
- artifact_id (response artifact)
- content_type_code
- headers
- final_url
- session reuse context when applicable

### post_captures
POST capture rows. Each row points to:
- url_id
- script_id
- request_artifact_id
- response_artifact_id
- content_type_code
- headers
- final_url
- session reuse context when applicable

## Iteration state

### crawl_jobs
Top-level crawl jobs scoped to a workspace and optionally to an apex domain.

### crawl_frontier
Retained as the queue/state table for iterative crawling. Stores:
- url_id
- source_capture_kind
- source_capture_id
- suggested_priority
- reason
- should_render
- queue status
- next eligible time

## Browser plugin and session reuse

### browser_sessions
Tracks a plugin recording session.

### browser_session_events
Time-window capture events with idempotent client event ids.

### session_credentials
Encrypted session materials with user/workspace ownership, allowlisted domains, expiry, revocation, and last usage.
