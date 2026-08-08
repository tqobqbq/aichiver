"""Site-AI lifecycle limit parsing and override resolution.

The platform owns the set of supported keys through its global defaults.  A
package may replace values for those keys, but cannot invent a resource that
the supervisor does not know how to enforce.  Deliberately, this module has no
maximum values: the accepted design allows operators and packages to choose
any positive finite value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Literal, TypeAlias


LimitPhase: TypeAlias = Literal["validation", "runtime"]
LimitValue: TypeAlias = int | float
LIMIT_PHASES: tuple[LimitPhase, ...] = ("validation", "runtime")
LIFECYCLE_LIMIT_NAMES: tuple[str, ...] = (
    "wall_seconds",
    "memory_bytes",
    "pids",
    "scratch_bytes",
    "result_bytes",
    "log_bytes",
    "rpc_bytes",
)


class LimitConfigurationError(ValueError):
    """A global default or package limit cannot be enforced safely."""


@dataclass(frozen=True, slots=True)
class LifecycleLimits:
    """Immutable values for both lifecycle execution phases."""

    validation: Mapping[str, LimitValue]
    runtime: Mapping[str, LimitValue]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "validation",
            MappingProxyType(dict(self.validation)),
        )
        object.__setattr__(
            self,
            "runtime",
            MappingProxyType(dict(self.runtime)),
        )

    def for_phase(self, phase: LimitPhase) -> Mapping[str, LimitValue]:
        if phase == "validation":
            return self.validation
        if phase == "runtime":
            return self.runtime
        raise LimitConfigurationError(f"unknown lifecycle limit phase: {phase!r}")

    def as_dict(self) -> dict[str, dict[str, LimitValue]]:
        return {
            "validation": dict(self.validation),
            "runtime": dict(self.runtime),
        }


def normalize_limit_config(
    value: object,
    *,
    label: str = "LIMITS",
) -> LifecycleLimits:
    """Validate the two-phase mapping without imposing a hidden ceiling."""

    if not isinstance(value, Mapping):
        raise LimitConfigurationError(f"{label} must be a mapping")
    keys = set(value)
    expected = set(LIMIT_PHASES)
    missing = expected - keys
    unknown = keys - expected
    if missing:
        raise LimitConfigurationError(
            f"{label} is missing phases: {', '.join(sorted(map(str, missing)))}"
        )
    if unknown:
        raise LimitConfigurationError(
            f"{label} has unknown phases: {', '.join(sorted(map(str, unknown)))}"
        )

    sections = {
        phase: _normalize_phase(value[phase], label=f'{label}["{phase}"]')
        for phase in LIMIT_PHASES
    }
    return LifecycleLimits(
        validation=sections["validation"],
        runtime=sections["runtime"],
    )


def resolve_effective_limits(
    global_defaults: LifecycleLimits | Mapping[str, object],
    package_overrides: LifecycleLimits | Mapping[str, object],
) -> LifecycleLimits:
    """Merge package values over validated global defaults.

    Supported keys come exclusively from the global configuration.  This
    makes an unknown package key fail closed while keeping the limit schema
    extensible without another registry.  Empty package sections are valid;
    empty global sections are not, because they would leave an invocation
    without any resource boundary.
    """

    defaults = _coerce_config(global_defaults, label="global lifecycle limits")
    overrides = _coerce_config(package_overrides, label="package LIMITS")
    effective: dict[LimitPhase, dict[str, LimitValue]] = {
        "validation": {},
        "runtime": {},
    }

    for phase in LIMIT_PHASES:
        phase_defaults = defaults.for_phase(phase)
        if not phase_defaults:
            raise LimitConfigurationError(
                f"global lifecycle limits for {phase} must not be empty"
            )
        phase_overrides = overrides.for_phase(phase)
        unknown = set(phase_overrides) - set(phase_defaults)
        if unknown:
            raise LimitConfigurationError(
                f"package LIMITS[{phase!r}] has unknown keys: "
                f"{', '.join(sorted(unknown))}"
            )
        for key, value in phase_overrides.items():
            if isinstance(phase_defaults[key], int) and not isinstance(value, int):
                raise LimitConfigurationError(
                    f"package LIMITS[{phase!r}][{key!r}] must be an integer"
                )
        merged = dict(phase_defaults)
        merged.update(phase_overrides)
        effective[phase] = merged

    return LifecycleLimits(
        validation=effective["validation"],
        runtime=effective["runtime"],
    )


def global_lifecycle_limits(settings: object | None = None) -> LifecycleLimits:
    """Build an environment baseline from a Settings-shaped object.

    Production next-run reads use ``DatabaseLifecycleLimitsProvider``; this
    helper does not make a mutable Settings singleton authoritative.
    """

    if settings is None:
        from webarchiver.settings import get_settings

        settings = get_settings()
    phases: dict[str, dict[str, LimitValue]] = {}
    for phase in LIMIT_PHASES:
        phases[phase] = {
            key: getattr(settings, f"site_ai_{phase}_{key}")
            for key in LIFECYCLE_LIMIT_NAMES
        }
    return normalize_limit_config(phases, label="global Site-AI lifecycle limits")


def _coerce_config(
    value: LifecycleLimits | Mapping[str, object],
    *,
    label: str,
) -> LifecycleLimits:
    if isinstance(value, LifecycleLimits):
        # Revalidate instances too; callers may have constructed one directly.
        return normalize_limit_config(value.as_dict(), label=label)
    return normalize_limit_config(value, label=label)


def _normalize_phase(value: object, *, label: str) -> dict[str, LimitValue]:
    if not isinstance(value, Mapping):
        raise LimitConfigurationError(f"{label} must be a mapping")
    normalized: dict[str, LimitValue] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key:
            raise LimitConfigurationError(
                f"{label} keys must be non-empty strings"
            )
        normalized[key] = _positive_finite(raw, label=f"{label}[{key!r}]")
    return normalized


def _positive_finite(value: object, *, label: str) -> LimitValue:
    if isinstance(value, bool) or type(value) not in {int, float}:
        raise LimitConfigurationError(f"{label} must be an integer or float")
    if value <= 0:
        raise LimitConfigurationError(f"{label} must be greater than zero")
    if isinstance(value, float) and not math.isfinite(value):
        raise LimitConfigurationError(f"{label} must be finite")
    return value


__all__ = [
    "LIMIT_PHASES",
    "LIFECYCLE_LIMIT_NAMES",
    "LifecycleLimits",
    "LimitConfigurationError",
    "LimitPhase",
    "LimitValue",
    "global_lifecycle_limits",
    "normalize_limit_config",
    "resolve_effective_limits",
]
