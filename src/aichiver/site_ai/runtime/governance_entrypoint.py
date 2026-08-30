from __future__ import annotations

from collections.abc import Mapping

from aichiver.site_ai.runtime.dispatch import dispatch_envelope


def dispatch_governance_envelope(
    value: Mapping[str, object],
    *,
    operation_runtime: object,
) -> dict[str, object]:
    """Run one validation or activation operation through governance."""

    services = getattr(operation_runtime, "services", None)
    if not callable(services):
        raise TypeError("operation_runtime must define services(envelope)")
    return dispatch_envelope(value, services_factory=services)


__all__ = ["dispatch_governance_envelope"]
