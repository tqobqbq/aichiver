from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Mapping, Sequence


POLICY_VERSION = "2026-05-16.1"


class RuntimeCapability(StrEnum):
    REQUESTS_FETCH = "requests_fetch"
    PROXY_FETCH = "proxy_fetch"
    BROWSER_NAVIGATE = "browser_navigate"
    BROWSER_CLICK = "browser_click"
    BROWSER_TYPE = "browser_type"
    BROWSER_WAIT = "browser_wait"
    BROWSER_SCROLL = "browser_scroll"
    BROWSER_SCREENSHOT = "browser_screenshot"
    EXTRACT_STRUCTURED = "extract_structured"
    COLLECT_LINKS = "collect_links"
    EMIT_CAPTURE = "emit_capture"
    EMIT_DISCOVERED_URL = "emit_discovered_url"


class RuntimeMode(StrEnum):
    REQUESTS_ONLY = "requests_only"
    SELECTIVE_RENDER = "selective_render"
    BROWSER_FIRST = "browser_first"


@dataclass(frozen=True)
class RuntimeCapabilityDecision:
    policy_version: str
    decision: str
    allowed: bool
    runtime_mode: str
    recommended_mode: str
    requested_capabilities: list[str]
    allowed_capabilities: list[str]
    blocked_capabilities: list[str]
    reasons: list[str]

    def as_dict(self) -> dict[str, object]:
        return {
            "policy_version": self.policy_version,
            "decision": self.decision,
            "allowed": self.allowed,
            "runtime_mode": self.runtime_mode,
            "recommended_mode": self.recommended_mode,
            "requested_capabilities": list(self.requested_capabilities),
            "allowed_capabilities": list(self.allowed_capabilities),
            "blocked_capabilities": list(self.blocked_capabilities),
            "reasons": list(self.reasons),
        }


REQUESTS_ONLY_CAPABILITIES = frozenset(
    {
        RuntimeCapability.REQUESTS_FETCH,
        RuntimeCapability.PROXY_FETCH,
        RuntimeCapability.EXTRACT_STRUCTURED,
        RuntimeCapability.COLLECT_LINKS,
        RuntimeCapability.EMIT_CAPTURE,
        RuntimeCapability.EMIT_DISCOVERED_URL,
    }
)
BROWSER_CAPABILITIES = frozenset(
    {
        RuntimeCapability.BROWSER_NAVIGATE,
        RuntimeCapability.BROWSER_CLICK,
        RuntimeCapability.BROWSER_TYPE,
        RuntimeCapability.BROWSER_WAIT,
        RuntimeCapability.BROWSER_SCROLL,
        RuntimeCapability.BROWSER_SCREENSHOT,
    }
)
SELECTIVE_RENDER_CAPABILITIES = REQUESTS_ONLY_CAPABILITIES | BROWSER_CAPABILITIES
BROWSER_FIRST_CAPABILITIES = SELECTIVE_RENDER_CAPABILITIES
ALL_CAPABILITIES = tuple(capability.value for capability in RuntimeCapability)
LEGACY_GENERATED_CAPABILITY_ALIASES = {
    "http_get": RuntimeCapability.REQUESTS_FETCH.value,
    "html_parse": RuntimeCapability.EXTRACT_STRUCTURED.value,
    "link_discovery": RuntimeCapability.COLLECT_LINKS.value,
    "structured_extraction": RuntimeCapability.EXTRACT_STRUCTURED.value,
    "render_view": RuntimeCapability.BROWSER_NAVIGATE.value,
}
LEGACY_NON_RUNTIME_CAPABILITIES = frozenset({"schema_declaration"})

_MODE_CAPABILITIES = {
    RuntimeMode.REQUESTS_ONLY: REQUESTS_ONLY_CAPABILITIES,
    RuntimeMode.SELECTIVE_RENDER: SELECTIVE_RENDER_CAPABILITIES,
    RuntimeMode.BROWSER_FIRST: BROWSER_FIRST_CAPABILITIES,
}


def evaluate_runtime_capability_policy(
    *,
    requested_capabilities: Sequence[RuntimeCapability | str],
    runtime_mode: RuntimeMode | str,
    reviewed_browser_first: bool = False,
) -> RuntimeCapabilityDecision:
    mode = _normalize_mode(runtime_mode)
    requested = _normalize_capabilities(requested_capabilities)
    known_values = {capability.value for capability in RuntimeCapability}
    unknown = [capability for capability in requested if capability not in known_values]
    allowed_values = {capability.value for capability in _MODE_CAPABILITIES[mode]}
    mode_blocked = [capability for capability in requested if capability in known_values and capability not in allowed_values]

    reasons: list[str] = []
    recommended_mode = mode.value
    if unknown:
        reasons.extend(f"unsupported capability: {capability}" for capability in unknown)
    if mode == RuntimeMode.REQUESTS_ONLY and mode_blocked:
        recommended_mode = RuntimeMode.SELECTIVE_RENDER.value
        reasons.extend(
            f"browser capability {capability} requires selective_render or browser_first"
            for capability in mode_blocked
        )
    elif mode_blocked:
        reasons.extend(f"capability {capability} is not allowed in {mode.value}" for capability in mode_blocked)
    if mode == RuntimeMode.BROWSER_FIRST and not reviewed_browser_first:
        reasons.append("browser_first requires explicit reviewed_browser_first grant")

    allowed = not reasons
    if allowed:
        reasons.append(_satisfied_reason(mode))

    return RuntimeCapabilityDecision(
        policy_version=POLICY_VERSION,
        decision="allow" if allowed else "block",
        allowed=allowed,
        runtime_mode=mode.value,
        recommended_mode=recommended_mode,
        requested_capabilities=requested,
        allowed_capabilities=sorted(allowed_values),
        blocked_capabilities=[*unknown, *mode_blocked],
        reasons=reasons,
    )


def normalize_legacy_generated_capabilities(values: Sequence[RuntimeCapability | str]) -> list[str]:
    normalized: list[str] = []
    for capability in _normalize_capabilities(values):
        if capability in LEGACY_NON_RUNTIME_CAPABILITIES:
            continue
        mapped = LEGACY_GENERATED_CAPABILITY_ALIASES.get(capability, capability)
        if mapped not in normalized:
            normalized.append(mapped)
    return normalized


def decide_browser_escalation(
    *,
    runtime_mode: RuntimeMode | str,
    requested_capabilities: Sequence[RuntimeCapability | str],
    signals: Mapping[str, object] | None = None,
    reviewed_browser_first: bool = False,
) -> RuntimeCapabilityDecision:
    mode = _normalize_mode(runtime_mode)
    requested = _normalize_capabilities(requested_capabilities)
    signal_map = dict(signals or {})
    policy_decision = evaluate_runtime_capability_policy(
        requested_capabilities=requested,
        runtime_mode=mode,
        reviewed_browser_first=reviewed_browser_first,
    )
    if not policy_decision.allowed:
        return policy_decision

    reasons = _selective_render_reasons(signal_map)
    recommended_mode = mode
    if reasons and mode == RuntimeMode.REQUESTS_ONLY:
        recommended_mode = RuntimeMode.SELECTIVE_RENDER

    interaction_reasons = _browser_first_reasons(requested, signal_map)
    if interaction_reasons and mode != RuntimeMode.BROWSER_FIRST:
        recommended_mode = RuntimeMode.BROWSER_FIRST
        reasons = interaction_reasons

    if recommended_mode == RuntimeMode.BROWSER_FIRST and not reviewed_browser_first:
        return RuntimeCapabilityDecision(
            policy_version=POLICY_VERSION,
            decision="block",
            allowed=False,
            runtime_mode=mode.value,
            recommended_mode=RuntimeMode.BROWSER_FIRST.value,
            requested_capabilities=requested,
            allowed_capabilities=policy_decision.allowed_capabilities,
            blocked_capabilities=[],
            reasons=[*reasons, "browser_first requires explicit reviewed_browser_first grant"],
        )

    if recommended_mode == mode:
        return RuntimeCapabilityDecision(
            policy_version=POLICY_VERSION,
            decision="allow",
            allowed=True,
            runtime_mode=mode.value,
            recommended_mode=mode.value,
            requested_capabilities=requested,
            allowed_capabilities=policy_decision.allowed_capabilities,
            blocked_capabilities=[],
            reasons=["no browser escalation required"],
        )

    return RuntimeCapabilityDecision(
        policy_version=POLICY_VERSION,
        decision="escalate",
        allowed=True,
        runtime_mode=mode.value,
        recommended_mode=recommended_mode.value,
        requested_capabilities=requested,
        allowed_capabilities=policy_decision.allowed_capabilities,
        blocked_capabilities=[],
        reasons=reasons,
    )


def _normalize_mode(value: RuntimeMode | str) -> RuntimeMode:
    try:
        return RuntimeMode(str(value))
    except ValueError as exc:
        raise ValueError("runtime_mode must be requests_only, selective_render, or browser_first") from exc


def _normalize_capabilities(values: Sequence[RuntimeCapability | str]) -> list[str]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise ValueError("requested_capabilities must be a sequence of capability names")
    normalized: list[str] = []
    for value in values:
        text = str(value).strip()
        if not text:
            raise ValueError("requested_capabilities must contain non-empty capability names")
        if text not in normalized:
            normalized.append(text)
    return normalized


def _satisfied_reason(mode: RuntimeMode) -> str:
    if mode == RuntimeMode.REQUESTS_ONLY:
        return "requests-only policy satisfied"
    if mode == RuntimeMode.SELECTIVE_RENDER:
        return "selective render policy satisfied"
    return "browser-first policy satisfied"


def _selective_render_reasons(signals: Mapping[str, object]) -> list[str]:
    reasons: list[str] = []
    if signals.get("empty_response"):
        reasons.append("requests fetch returned empty response")
    if signals.get("js_required_marker"):
        reasons.append("page contains JavaScript-required marker")
    if signals.get("rendered_content_required"):
        reasons.append("rendered content is required for extraction")
    return reasons


def _browser_first_reasons(requested: Sequence[str], signals: Mapping[str, object]) -> list[str]:
    reasons: list[str] = []
    interactive = {RuntimeCapability.BROWSER_CLICK.value, RuntimeCapability.BROWSER_SCROLL.value}
    if any(capability in interactive for capability in requested):
        reasons.append("requested browser interaction capability")
    if signals.get("interaction_required"):
        reasons.append("interaction-required signal present")
    if signals.get("session_required"):
        reasons.append("browser session is required")
    return reasons
