from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from aichiver.site_ai.package.layout import default_package_layout
from aichiver.site_ai.runtime.dispatch import dispatch_envelope
from aichiver.site_ai.runtime.governance import (
    ProductionGovernanceOperationRuntime,
)
from aichiver.site_ai.source.candidates import CandidateStore
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


@lru_cache(maxsize=1)
def _runtime() -> ProductionGovernanceOperationRuntime:
    layout = default_package_layout()
    repository = PackageRepository(layout)
    releases = PackageReleaseStore(layout, repository)
    return ProductionGovernanceOperationRuntime(
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=CandidateStore(layout.candidates),
    )


def dispatch_governance_envelope(
    value: Mapping[str, object],
) -> dict[str, object]:
    """Run one validation or activation operation through governance."""

    return dispatch_envelope(value, services_factory=_runtime().services)


__all__ = ["dispatch_governance_envelope"]
