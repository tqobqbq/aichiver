# Script Runtime Capabilities

Runtime capability policy version: `2026-05-16.1`.
Generated-script wrapper policy version: `2026-07-25.1`.

Scripts may declare capabilities in `capability_policy.requested_capabilities`.
`load_script_module()` includes them in `__webarchiver_contract_report__`, and
`webarchiver script-doctor <script.py>` prints the same contract report.
This import/report path does not enforce a syscall, filesystem, or outbound
network sandbox, and capability declarations alone do not grant or remove
Python process privileges.

## Capability Vocabulary

Requests / data capabilities:

- `requests_fetch`
- `proxy_fetch`
- `extract_structured`
- `collect_links`
- `emit_capture`
- `emit_discovered_url`

Browser capabilities:

- `browser_navigate`
- `browser_click`
- `browser_type`
- `browser_wait`
- `browser_scroll`
- `browser_screenshot`

`evaluate_runtime_capability_policy()` blocks unknown capability names when it
is called. The generated-script wrapper builder revalidates declarations under
its separate policy. Autonomous draft governance uses a separate AST/role
allowlist to inspect generated source before import; it does not derive that
source gate from `requested_capabilities`. Importing an arbitrary hand-written
script with `load_script_module()` only reports its declarations and issues; it
does not independently apply either generated-script gate.

## Runtime Modes

These modes are policy-helper vocabulary, not a persisted per-script grant
control plane. The current browser-needed detector calls the helper with
`requests_only` and `requests_fetch`.

| Mode | Allows | Notes |
|---|---|---|
| `requests_only` | Requests / data capabilities only | Browser capabilities are blocked and recommend `selective_render` |
| `selective_render` | Requests / data and browser capabilities | Used when render signals justify browser escalation |
| `browser_first` | Requests / data and browser capabilities | Allowed only when the caller passes `reviewed_browser_first=True` |

## Escalation Signals

`decide_browser_escalation()` may recommend `selective_render` when requests-only
capture produces one of these signals:

- `empty_response`
- `js_required_marker`
- `rendered_content_required`

It may recommend `browser_first` when interaction or session state is required:

- requested `browser_click` or `browser_scroll`
- `interaction_required`
- `session_required`

`evaluate_runtime_capability_policy()` blocks `browser_first` unless its caller
passes `reviewed_browser_first=True`; current production code does not persist
or supply a per-script reviewed-browser-first grant.
