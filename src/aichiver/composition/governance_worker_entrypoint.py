"""Composition-owned validation and activation worker entrypoint."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from aichiver.db.session import DirectSessionLocal
from aichiver.site_ai.extensions.blacklist import load_apex_blacklist
from aichiver.site_ai.package.layout import default_package_layout
from aichiver.site_ai.runtime.governance import (
    ProductionGovernanceOperationRuntime,
)
from aichiver.site_ai.runtime.governance_entrypoint import (
    dispatch_governance_envelope as dispatch_runtime_envelope,
)
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.settings import execution_settings


@lru_cache(maxsize=1)
def _runtime() -> ProductionGovernanceOperationRuntime:
    layout = default_package_layout()
    repository = PackageRepository(layout)
    repository.ensure()
    with DirectSessionLocal() as db:
        url_blacklist = load_apex_blacklist(db)
    return ProductionGovernanceOperationRuntime(
        layout=layout,
        repository=repository,
        exports=CommitExportStore(layout, repository),
        application_deployment_revision=(
            execution_settings().application_deployment_revision
        ),
        url_blacklist=url_blacklist,
    )


def dispatch_governance_envelope(
    value: Mapping[str, object],
) -> dict[str, object]:
    """Dispatch with governance-owned source and workflow capabilities."""

    return dispatch_runtime_envelope(value, operation_runtime=_runtime())


__all__ = ["dispatch_governance_envelope"]
