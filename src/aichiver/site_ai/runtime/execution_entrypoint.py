from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from aichiver.site_ai.package.layout import default_package_layout
from aichiver.site_ai.runtime.dispatch import dispatch_envelope
from aichiver.site_ai.runtime.production import (
    ProductionExecutionOperationRuntime,
)
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.accepted import AcceptedSourceReader
from aichiver.site_ai.source.current import CurrentReleaseReader


@lru_cache(maxsize=1)
def _runtime() -> ProductionExecutionOperationRuntime:
    layout = default_package_layout()
    releases = CurrentReleaseReader(layout, AcceptedSourceReader(layout))
    return ProductionExecutionOperationRuntime(
        current_packages=CurrentPackageSnapshots(releases),
    )


def dispatch_execution_envelope(
    value: Mapping[str, object],
) -> dict[str, object]:
    """Run one accepted-package operation through the execution graph."""

    return dispatch_envelope(value, services_factory=_runtime().services)


__all__ = ["dispatch_execution_envelope"]
