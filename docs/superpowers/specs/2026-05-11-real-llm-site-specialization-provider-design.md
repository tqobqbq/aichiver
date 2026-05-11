# Real LLM Site Specialization Provider Design

## Goal

Productize the first AI specialization slice by replacing the current heuristic-only
`ClaudeProvider` path with a real OpenAI/Codex-compatible Responses API provider
that uses the existing Codex configuration shape.

This is the first step toward full productization, not the whole productization
program. The slice focuses on making `profile -> generate -> evaluate` a real,
auditable LLM-backed workflow while preserving the existing generated script API
and route package governance direction.

## Context

The current repository documents WebArchiver as a Python-first archival crawler
platform whose differentiator is script-driven, governable site specialization.
The docs identify the near-term priority as `LLM-generated site scripts +
structured extraction`.

Current implementation reality:

- `src/webarchiver/ai/providers/claude.py` is deterministic heuristic code, not
  a real model provider.
- `src/webarchiver/application/generated_workflow.py` already gives the right
  orchestration location for generated scripts.
- `src/webarchiver/application/script_generation.py` writes generated scripts
  through templates.
- `src/webarchiver/api/routes_generated_scripts.py` is the mounted HTTP surface
  for generated scripts.
- Route package governance and trial execution already exist separately under
  `route_packages/` and `worker/`.

Local Codex configuration is available at `/root/.codex/config.toml`. It contains
a top-level `model`, a top-level `model_provider`, and provider entries with
`base_url` and `wire_api = "responses"`. The environment also has
`OPENAI_API_KEY`. Secret values must never be logged or returned through API
payloads.

## Recommended Approach

Implement a direct real LLM provider now, but keep the integration bounded:

1. Resolve model, base URL, and Responses API wire mode from Codex-compatible
   configuration.
2. Resolve the API key from application environment variables, not by exposing
   stored credentials in responses or logs.
3. Call the OpenAI Python SDK through a small injected client boundary so unit
   tests can use fakes.
4. Require structured JSON output from the model for profile and generation
   stages.
5. Keep generated Python file writing behind the existing template writer rather
   than writing arbitrary model text directly to disk.
6. Keep trial evaluation in `GeneratedScriptWorkflow` / existing archive service
   paths, and return explicit acceptance evidence.

This gives a real model call without weakening governance or making tests depend
on network access.

## Scope

In scope:

- Add an OpenAI SDK dependency.
- Add Codex-compatible config resolution for AI provider settings.
- Replace heuristic `ClaudeProvider.profile()` and `ClaudeProvider.generate()`
  with real Responses API calls.
- Keep deterministic tests by injecting fake clients.
- Add structured validation for model output.
- Add explicit evaluation acceptance status around trial runs.
- Update generated-script API tests and provider tests.
- Document the provider configuration path and operational behavior.

Out of scope for this slice:

- Route package generation from LLM output.
- Full route package promotion automation.
- Worker isolation changes.
- Container sandboxing, memory budgets, network egress policy, or filesystem
  sandboxing.
- Full prompt/model lineage persistence in new database tables.
- Full-text indexing, WARC/WACZ export, replay QA, browser action DSL, or durable
  frontier leases.

## Architecture

### Configuration Resolver

Add a focused resolver under `src/webarchiver/ai/`:

- Reads a Codex-compatible TOML config path.
- Defaults to `/root/.codex/config.toml`.
- Allows override via `WEBARCHIVER_CODEX_CONFIG_PATH`.
- Selects the active provider from top-level `model_provider`.
- Reads:
  - top-level `model`
  - provider `base_url`
  - provider `wire_api`
  - optional provider `name`
  - optional provider `env_key`
- Requires `wire_api == "responses"`.
- Resolves the API key from:
  1. `WEBARCHIVER_AI_API_KEY`
  2. provider `env_key`, if present and set in the process environment
  3. `OPENAI_API_KEY`

The resolver must never return inline API keys from API responses. It may return
an internal dataclass containing the key for client construction.

### Provider Client Boundary

`ClaudeProvider` remains the default provider class for compatibility, but it
becomes a real provider backed by the OpenAI SDK.

Constructor dependencies:

- config resolver or resolved config
- client factory
- response parser

The default client factory creates an OpenAI client with:

- `api_key`
- `base_url` from Codex provider config

The provider uses the Responses API because the active Codex config declares
`wire_api = "responses"`.

### Profile Stage

`profile(samples=...)` sends the model a compact, structured prompt containing:

- sample URLs
- optional sample titles or HTML snippets if present in the payload
- target site type hints: forum, blog, personal site
- required output schema

The returned profile payload must include:

- `provider`
- `stage = "profile"`
- `model`
- `status`
- `samples`
- `suggested_script_name`
- `page_types`
- `url_patterns`
- `list_detail_relationships`
- `risk_flags`
- `confidence`

If the model response is invalid JSON or misses required fields, the provider
raises a typed configuration/output error. The API layer should surface this as a
structured failure rather than silently generating weak code.

### Generate Stage

`generate(profile=..., samples=...)` asks the model for a script generation plan,
not arbitrary Python source.

The returned generation plan must include:

- `script_name`
- `transport`
- `script_tables`
- `render_label`
- `template_hints`
- `validation_notes`

The provider then calls the existing `generate_script_file()` with the validated
plan. The generated Python remains template-derived and constrained to the
current script contract.

This keeps the first real LLM integration auditable and avoids treating raw model
text as trusted code.

### Evaluate / Acceptance Stage

`evaluate(...)` keeps the existing trial execution path but returns stronger
evidence:

- `trial_count`
- `successful_trials`
- `failed_trials`
- `trial_results`
- `acceptance.status`
- `acceptance.reason`

Acceptance rules for this MVP:

- No trial URLs: `not_evaluated`
- All trial URLs succeed: `accepted`
- Some trial URLs succeed and some fail: `needs_review`
- No trial URLs succeed: `rejected`

Trial success is derived from result dictionaries that include a `capture_id` or
a `status` value indicating trial capture success. Trial failures and exceptions
must be preserved in evidence without marking the public URL state as formally
successful.

### API Response Shape

`GeneratedScriptWorkflow.create_and_optionally_trial()` keeps its current top
level keys for compatibility:

- `profile`
- `generation`
- `evaluation`
- `registration`
- `script_id`
- `script_path`
- `script_name`
- `status`

It should also expose:

- `provider`
- `pipeline_stage`
- `acceptance`
- `lineage`

The `lineage` object should include model, provider name, and config source path.
It must not include API keys, bearer tokens, request headers, or full secrets.

## Error Handling

Typed errors should cover:

- Codex config file missing
- active provider missing from config
- provider wire API not `responses`
- API key missing
- model response invalid JSON
- model response missing required fields
- OpenAI SDK request failure

Errors should be structured enough for API callers and operator logs to tell the
difference between configuration failure, provider failure, and output validation
failure.

## Testing Strategy

Unit tests should not call the real API.

Required coverage:

- Config resolver reads model/provider/base URL/wire API from a temporary Codex
  config file.
- Config resolver rejects non-Responses provider config.
- Config resolver resolves API key from environment without logging the value.
- `ClaudeProvider.profile()` sends a request through a fake Responses client and
  returns validated profile output.
- `ClaudeProvider.generate()` validates a generation plan and calls
  `generate_script_file()`.
- Invalid JSON or missing required fields produces a typed error.
- `evaluate()` returns `not_evaluated`, `accepted`, `needs_review`, or
  `rejected` based on trial outcomes.
- Generated scripts API keeps the existing response keys and includes acceptance
  evidence.

Focused test commands:

- `pytest tests/unit/test_ai_codex_config.py -q`
- `pytest tests/unit/test_claude_provider.py -q`
- `pytest tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py -q`

Final verification:

- `pytest -q`
- `git diff --check`
- `python3 -m compileall src/webarchiver/ai src/webarchiver/application/generated_workflow.py`

## Documentation Updates

Update:

- `docs/operator-quickstart.md`
- `docs/script-authoring.md`
- `docs/external-project-comparison.md`

The docs should state:

- Generated script specialization can use Codex/OpenAI-compatible Responses API
  config.
- Required env vars are `OPENAI_API_KEY` or `WEBARCHIVER_AI_API_KEY`.
- `WEBARCHIVER_CODEX_CONFIG_PATH` can override the default Codex config file.
- Unit tests use fake clients and do not require network.
- Generated code still goes through template generation and trial governance.

## Completion Criteria

This slice is complete when:

- The provider makes real Responses API calls when configured with valid Codex
  settings and an API key.
- Unit tests prove provider behavior through fake clients.
- Invalid model output cannot create scripts.
- Generated scripts still use existing template generation.
- Trial evaluation returns explicit acceptance evidence.
- API response shape remains backward-compatible.
- Documentation describes setup and operational boundaries.
- Full test suite passes.

## Deferred Work

The following remain future productization tracks:

- Storing prompt/model/response lineage in dedicated database tables.
- Generating governed route packages instead of only generated script files.
- Running generated scripts in an independently budgeted worker path by default.
- Real route package acceptance scoring before activation.
- Full structured extraction schemas and benchmark datasets.
- Durable frontier leases and adaptive host budgets.
- Full-text index backend and replay/export product surfaces.
