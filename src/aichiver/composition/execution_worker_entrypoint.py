"""Composition-owned accepted-package worker entrypoint."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from aichiver.application.learning.page_rewards import (
    build_authoritative_page_reward_resolver,
)
from aichiver.db.session import DirectSessionLocal
from aichiver.site_ai.extensions.blacklist import load_apex_blacklist
from aichiver.site_ai.package.layout import default_package_layout
from aichiver.site_ai.runtime.execution_entrypoint import (
    dispatch_execution_envelope as dispatch_runtime_envelope,
)
from aichiver.site_ai.runtime.production import (
    ProductionExecutionOperationRuntime,
)
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.settings import execution_settings


@lru_cache(maxsize=1)
def _runtime() -> ProductionExecutionOperationRuntime:
    layout = default_package_layout()
    repository = PackageRepository(layout)
    repository.ensure()
    current = CurrentReleaseReader(
        layout,
        CommitExportStore(layout, repository),
        DirectSessionLocal,
        application_deployment_revision=(
            execution_settings().application_deployment_revision
        ),
    )
    with DirectSessionLocal() as db:
        url_blacklist = load_apex_blacklist(db)
    return ProductionExecutionOperationRuntime(
        current_packages=CurrentPackageSnapshots(current),
        page_reward_resolver=build_authoritative_page_reward_resolver(
            DirectSessionLocal
        ),
        url_blacklist=url_blacklist,
    )


def dispatch_execution_envelope(
    value: Mapping[str, object],
) -> dict[str, object]:
    """Dispatch with the authoritative page-D resolver at the composition edge."""

    return dispatch_runtime_envelope(value, operation_runtime=_runtime())


__all__ = ["dispatch_execution_envelope"]
