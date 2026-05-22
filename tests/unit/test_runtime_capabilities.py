from __future__ import annotations

from webarchiver.runtime_capabilities import (
    RuntimeCapability,
    RuntimeMode,
    decide_browser_escalation,
    evaluate_runtime_capability_policy,
    normalize_legacy_generated_capabilities,
)


def test_requests_only_allows_requests_fetch_and_audits_reason() -> None:
    decision = evaluate_runtime_capability_policy(
        requested_capabilities=[
            RuntimeCapability.REQUESTS_FETCH,
            RuntimeCapability.COLLECT_LINKS,
            RuntimeCapability.EMIT_DISCOVERED_URL,
        ],
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
    )

    assert decision.allowed is True
    assert decision.decision == "allow"
    assert decision.runtime_mode == "requests_only"
    assert decision.recommended_mode == "requests_only"
    assert decision.reasons == ["requests-only policy satisfied"]


def test_requests_only_allows_proxy_fetch_as_controlled_access_capability() -> None:
    decision = evaluate_runtime_capability_policy(
        requested_capabilities=[
            RuntimeCapability.REQUESTS_FETCH,
            "proxy_fetch",
            RuntimeCapability.EXTRACT_STRUCTURED,
        ],
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
    )

    assert decision.allowed is True
    assert decision.decision == "allow"
    assert decision.runtime_mode == "requests_only"
    assert "proxy_fetch" in decision.allowed_capabilities


def test_requests_only_blocks_browser_actions_with_actionable_reason() -> None:
    decision = evaluate_runtime_capability_policy(
        requested_capabilities=[
            RuntimeCapability.REQUESTS_FETCH,
            RuntimeCapability.BROWSER_CLICK,
        ],
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
    )

    assert decision.allowed is False
    assert decision.decision == "block"
    assert decision.recommended_mode == "selective_render"
    assert "browser capability browser_click requires selective_render or browser_first" in decision.reasons


def test_selective_render_allows_browser_navigation_and_non_persistent_actions() -> None:
    decision = evaluate_runtime_capability_policy(
        requested_capabilities=[
            "requests_fetch",
            "browser_navigate",
            "browser_wait",
            "browser_type",
            "browser_screenshot",
            "extract_structured",
            "emit_capture",
        ],
        runtime_mode="selective_render",
    )

    assert decision.allowed is True
    assert decision.decision == "allow"
    assert decision.runtime_mode == "selective_render"
    assert decision.reasons == ["selective render policy satisfied"]


def test_browser_first_requires_explicit_governance_grant() -> None:
    decision = evaluate_runtime_capability_policy(
        requested_capabilities=[
            RuntimeCapability.BROWSER_NAVIGATE,
            RuntimeCapability.BROWSER_SCROLL,
            RuntimeCapability.EXTRACT_STRUCTURED,
        ],
        runtime_mode=RuntimeMode.BROWSER_FIRST,
    )

    assert decision.allowed is False
    assert decision.decision == "block"
    assert decision.recommended_mode == "browser_first"
    assert "browser_first requires explicit reviewed_browser_first grant" in decision.reasons

    granted = evaluate_runtime_capability_policy(
        requested_capabilities=[
            RuntimeCapability.BROWSER_NAVIGATE,
            RuntimeCapability.BROWSER_SCROLL,
            RuntimeCapability.EXTRACT_STRUCTURED,
        ],
        runtime_mode=RuntimeMode.BROWSER_FIRST,
        reviewed_browser_first=True,
    )

    assert granted.allowed is True
    assert granted.reasons == ["browser-first policy satisfied"]


def test_unknown_capability_is_blocked() -> None:
    decision = evaluate_runtime_capability_policy(
        requested_capabilities=["requests_fetch", "filesystem_write"],
        runtime_mode="requests_only",
    )

    assert decision.allowed is False
    assert decision.decision == "block"
    assert decision.blocked_capabilities == ["filesystem_write"]
    assert "unsupported capability: filesystem_write" in decision.reasons


def test_browser_escalation_recommends_selective_render_for_render_signals() -> None:
    decision = decide_browser_escalation(
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
        requested_capabilities=[RuntimeCapability.REQUESTS_FETCH],
        signals={"empty_response": True, "js_required_marker": True},
    )

    assert decision.allowed is True
    assert decision.decision == "escalate"
    assert decision.runtime_mode == "requests_only"
    assert decision.recommended_mode == "selective_render"
    assert decision.reasons == [
        "requests fetch returned empty response",
        "page contains JavaScript-required marker",
    ]


def test_browser_escalation_recommends_browser_first_for_interaction_capabilities() -> None:
    decision = decide_browser_escalation(
        runtime_mode="selective_render",
        requested_capabilities=[RuntimeCapability.BROWSER_CLICK, RuntimeCapability.BROWSER_WAIT],
        signals={"interaction_required": True},
        reviewed_browser_first=True,
    )

    assert decision.allowed is True
    assert decision.decision == "escalate"
    assert decision.recommended_mode == "browser_first"
    assert "interaction-required signal present" in decision.reasons


def test_legacy_generated_capabilities_map_to_runtime_capabilities() -> None:
    assert normalize_legacy_generated_capabilities(
        ["http_get", "html_parse", "link_discovery", "structured_extraction", "http_get"]
    ) == [
        "requests_fetch",
        "extract_structured",
        "collect_links",
    ]
