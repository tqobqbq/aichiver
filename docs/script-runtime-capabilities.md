# Script Runtime Capabilities

Runtime capability policy version: `2026-05-16.1`.

Scripts declare capabilities in `capability_policy.requested_capabilities`.
`load_script_module()` includes them in `__webarchiver_contract_report__`, and
`webarchiver script-doctor <script.py>` prints the same contract report.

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

Unknown capability names are blocked.

## Runtime Modes

| Mode | Allows | Notes |
|---|---|---|
| `requests_only` | Requests / data capabilities only | Browser capabilities are blocked and recommend `selective_render` |
| `selective_render` | Requests / data and browser capabilities | Used when render signals justify browser escalation |
| `browser_first` | Requests / data and browser capabilities | Requires explicit `reviewed_browser_first` grant |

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

`browser_first` remains blocked until the script has an explicit reviewed grant.
