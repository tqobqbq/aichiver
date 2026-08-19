"""Host-sealed failure evidence for autonomous authoring sessions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


class TargetValidationError(RuntimeError):
    """The host refused the requested isolated target."""


class SupervisorStateError(RuntimeError):
    """The authoring supervisor received an invalid state transition."""


class AutonomousSessionDeadlineExceeded(SupervisorStateError):
    """The active model-call wall deadline was exhausted."""

    def __init__(self, metrics: Mapping[str, object]) -> None:
        self.metrics = dict(metrics)
        super().__init__(
            "autonomous model-call wall deadline exceeded "
            f"after {float(metrics.get('timeout_seconds') or 0):g}s during "
            f"{metrics.get('stage') or 'unknown'}"
        )


_GENERATION_FAILURE_SEAL = object()
_GENERATION_FAILURE_PROFILE = "aichiver-site-ai-generation-failure-v1"
_GENERATION_FAILURE_PHASES = frozenset(
    {"provider_turn", "finish_validation", "post_generation", "unknown"}
)
_GENERATION_FAILURE_ACTIONS = frozenset(
    {
        "model_visible_leakage",
        "budget_exhausted",
        "provider_stall",
        "timeout",
        "transport_error",
        "invalid_control_envelope",
        "invalid_session_identity",
        "host_integrity_error",
        "unknown",
    }
)
_GENERATION_FAILURE_VISIBILITY_PHASES = frozenset(
    {"prelaunch", "attempt", "terminal_rollout", "unknown"}
)


@dataclass(frozen=True, slots=True)
class _GenerationFailureProjection:
    """Low-cardinality failure evidence sealed at a host control point."""

    phase: str
    action: str
    visibility_phase: str | None
    _seal: object

    def __post_init__(self) -> None:
        if (
            type(self.phase) is not str
            or self.phase not in _GENERATION_FAILURE_PHASES
            or type(self.action) is not str
            or self.action not in _GENERATION_FAILURE_ACTIONS
            or (
                self.visibility_phase is not None
                and (
                    type(self.visibility_phase) is not str
                    or self.visibility_phase not in _GENERATION_FAILURE_VISIBILITY_PHASES
                    or self.action != "model_visible_leakage"
                )
            )
            or self._seal is not _GENERATION_FAILURE_SEAL
        ):
            raise ValueError("generation failure projection is invalid")


def seal_generation_failure(
    *,
    phase: str,
    action: str,
    visibility_phase: str | None = None,
) -> _GenerationFailureProjection:
    """Create evidence only from a host-owned, fixed-enum control point."""

    return _GenerationFailureProjection(
        phase=phase,
        action=action,
        visibility_phase=visibility_phase,
        _seal=_GENERATION_FAILURE_SEAL,
    )


def trusted_generation_failure_projection(
    value: object,
) -> _GenerationFailureProjection | None:
    """Reject mappings, subclasses, and objects without the private seal."""

    if type(value) is not _GenerationFailureProjection:
        return None
    try:
        phase = object.__getattribute__(value, "phase")
        action = object.__getattribute__(value, "action")
        visibility_phase = object.__getattribute__(value, "visibility_phase")
        seal = object.__getattribute__(value, "_seal")
    except (AttributeError, TypeError):
        return None
    if (
        seal is not _GENERATION_FAILURE_SEAL
        or type(phase) is not str
        or phase not in _GENERATION_FAILURE_PHASES
        or type(action) is not str
        or action not in _GENERATION_FAILURE_ACTIONS
        or (
            visibility_phase is not None
            and (
                type(visibility_phase) is not str
                or visibility_phase not in _GENERATION_FAILURE_VISIBILITY_PHASES
                or action != "model_visible_leakage"
            )
        )
    ):
        return None
    return value


def generation_failure_projection_payload(value: object) -> dict[str, str] | None:
    """Render a fresh value-free payload only for genuinely sealed evidence."""

    projection = trusted_generation_failure_projection(value)
    if projection is None:
        return None
    payload = {
        "profile": _GENERATION_FAILURE_PROFILE,
        "phase": projection.phase,
        "action": projection.action,
    }
    if projection.visibility_phase is not None:
        payload["visibility_phase"] = projection.visibility_phase
    return payload


def model_visible_leakage_failed(metrics: Mapping[str, object]) -> bool:
    audit = metrics.get("model_visible_leakage_audit")
    return isinstance(audit, Mapping) and audit.get("passed") is False
