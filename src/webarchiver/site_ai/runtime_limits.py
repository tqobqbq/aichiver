"""Fresh database-backed defaults for Site-AI lifecycle limits.

The environment supplies only the immutable process baseline.  Every call
reads the operator overrides from ``runtime_settings`` through the caller's
already-bound global execution scope; there is deliberately no process cache.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import math

from sqlalchemy.orm import Session

from webarchiver.db.models import RuntimeSetting
from webarchiver.route_packages.execution_context import current_execution_scope
from webarchiver.site_ai.limits import (
    LIFECYCLE_LIMIT_NAMES,
    LIMIT_PHASES,
    LifecycleLimits,
    LimitConfigurationError,
    LimitValue,
    normalize_limit_config,
)


_INTEGER_LIMIT_NAMES = frozenset(LIFECYCLE_LIMIT_NAMES) - {"wall_seconds"}
_SETTING_BINDINGS = {
    f"site_ai_{phase}_{name}": (phase, name)
    for phase in LIMIT_PHASES
    for name in LIFECYCLE_LIMIT_NAMES
}
SITE_AI_LIMIT_SETTING_KEYS = frozenset(_SETTING_BINDINGS)


class RuntimeLimitSettingError(LimitConfigurationError):
    """A persisted Site-AI limit exists but cannot be enforced safely."""


class DatabaseLifecycleLimitsProvider:
    """Return one immutable, freshly queried lifecycle-limit snapshot."""

    def __init__(
        self,
        session_factory: Callable[..., Session],
        environment_baseline: LifecycleLimits | Mapping[str, object],
    ) -> None:
        if not callable(session_factory):
            raise TypeError("runtime limit session_factory must be callable")
        baseline = normalize_limit_config(
            (
                environment_baseline.as_dict()
                if isinstance(environment_baseline, LifecycleLimits)
                else environment_baseline
            ),
            label="environment Site-AI lifecycle limits",
        )
        self._baseline = _require_exact_schema(
            baseline,
            label="environment Site-AI lifecycle limits",
        )
        self._session_factory = session_factory

    def __call__(self) -> LifecycleLimits:
        scope = current_execution_scope()
        scope.assert_active()
        with self._session_factory(execution_scope=scope) as db:
            rows = (
                db.query(RuntimeSetting)
                .filter(RuntimeSetting.key.like(r"site_ai\_%", escape="\\"))
                .all()
            )
            overrides = _validated_overrides(rows)
            scope.assert_active()
        scope.assert_active()

        phases = self._baseline.as_dict()
        for key, value in overrides.items():
            phase, name = _SETTING_BINDINGS[key]
            phases[phase][name] = value
        return LifecycleLimits(
            validation=phases["validation"],
            runtime=phases["runtime"],
        )


def _require_exact_schema(
    limits: LifecycleLimits,
    *,
    label: str,
) -> LifecycleLimits:
    phases: dict[str, dict[str, LimitValue]] = {}
    expected = set(LIFECYCLE_LIMIT_NAMES)
    for phase in LIMIT_PHASES:
        values = dict(limits.for_phase(phase))
        if set(values) != expected:
            raise LimitConfigurationError(
                f"{label} {phase} keys must be exactly: "
                f"{', '.join(LIFECYCLE_LIMIT_NAMES)}"
            )
        phases[phase] = {
            name: _validated_value(
                f"site_ai_{phase}_{name}",
                name,
                values[name],
                error_type=LimitConfigurationError,
            )
            for name in LIFECYCLE_LIMIT_NAMES
        }
    return LifecycleLimits(
        validation=phases["validation"],
        runtime=phases["runtime"],
    )


def _validated_overrides(rows: Iterable[object]) -> dict[str, LimitValue]:
    overrides: dict[str, LimitValue] = {}
    for row in rows:
        key = getattr(row, "key", None)
        binding = _SETTING_BINDINGS.get(key)
        if binding is None:
            if isinstance(key, str) and key.startswith("site_ai_"):
                raise RuntimeLimitSettingError(
                    f"runtime setting {key} is not a supported Site-AI limit"
                )
            continue
        if key in overrides:
            raise RuntimeLimitSettingError(
                f"runtime setting {key} is duplicated"
            )
        payload = getattr(row, "value_json", None)
        if not isinstance(payload, Mapping) or "value" not in payload:
            raise RuntimeLimitSettingError(
                f"runtime setting {key} must contain value_json.value"
            )
        _phase, name = binding
        overrides[key] = _validated_value(
            key,
            name,
            payload["value"],
            error_type=RuntimeLimitSettingError,
        )
    return overrides


def _validated_value(
    key: str,
    name: str,
    value: object,
    *,
    error_type: type[LimitConfigurationError],
) -> LimitValue:
    if name in _INTEGER_LIMIT_NAMES:
        if isinstance(value, bool) or type(value) is not int or value <= 0:
            raise error_type(
                f"runtime setting {key} must be a positive integer"
            )
        return value
    if isinstance(value, bool) or type(value) not in {int, float}:
        raise error_type(
            f"runtime setting {key} must be a positive finite number"
        )
    try:
        normalized = float(value)
    except OverflowError as exc:
        raise error_type(
            f"runtime setting {key} must be a positive finite number"
        ) from exc
    if normalized <= 0 or not math.isfinite(normalized):
        raise error_type(
            f"runtime setting {key} must be a positive finite number"
        )
    return normalized


__all__ = [
    "DatabaseLifecycleLimitsProvider",
    "RuntimeLimitSettingError",
    "SITE_AI_LIMIT_SETTING_KEYS",
]
