"""Real PostgreSQL operation targets for learning integration proofs.

The targets keep the normal trusted-worker and production dispatch machinery.
Only filesystem/database composition is supplied by the integration test, and
the second target injects loss of the COMMIT acknowledgement *after* the real
PostgreSQL commit has completed.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker


def dispatch_production_envelope(value: Mapping[str, object]) -> dict[str, object]:
    return _dispatch(value, lose_commit_acknowledgement=False)


def dispatch_commit_ack_loss_envelope(
    value: Mapping[str, object],
) -> dict[str, object]:
    return _dispatch(value, lose_commit_acknowledgement=True)


def _dispatch(
    value: Mapping[str, object],
    *,
    lose_commit_acknowledgement: bool,
) -> dict[str, object]:
    from aichiver.application.learning.page_rewards import (
        build_authoritative_page_reward_resolver,
    )
    from aichiver.db.session import DirectSessionLocal, engine
    from aichiver.site_ai.extensions.blacklist import load_apex_blacklist
    from aichiver.site_ai.package.layout import PackageLayout
    import aichiver.site_ai.runtime.operation_graph as operation_graph
    from aichiver.site_ai.runtime.execution_entrypoint import (
        dispatch_execution_envelope,
    )
    from aichiver.site_ai.runtime.production import (
        ProductionExecutionOperationRuntime,
    )
    from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
    from aichiver.site_ai.source.current import CurrentReleaseReader
    from aichiver.site_ai.source.exports import CommitExportStore
    from aichiver.site_ai.source.repository import PackageRepository

    layout = PackageLayout(
        state_root=_required_path("AICHIVER_TEST_PACKAGE_STORE_ROOT"),
        default_package_root=_required_path("AICHIVER_TEST_PACKAGE_SOURCE_ROOT"),
        project_root=_required_path("AICHIVER_TEST_PACKAGE_PROJECT_ROOT"),
    )
    operation_graph.default_package_layout = lambda: layout
    if lose_commit_acknowledgement:
        factory = sessionmaker(
            bind=engine,
            class_=_CommitAcknowledgementLostSession,
            autoflush=False,
            expire_on_commit=False,
        )
    else:
        factory = DirectSessionLocal
    repository = PackageRepository(layout)
    exports = CommitExportStore(layout, repository)
    with DirectSessionLocal() as db:
        url_blacklist = load_apex_blacklist(db)
    runtime = ProductionExecutionOperationRuntime(
        current_packages=CurrentPackageSnapshots(
            CurrentReleaseReader(
                layout,
                exports,
                factory,
                application_deployment_revision="test-deployment",
            )
        ),
        session_factory=factory,
        page_reward_resolver=build_authoritative_page_reward_resolver(factory),
        url_blacklist=url_blacklist,
    )
    return dispatch_execution_envelope(value, operation_runtime=runtime)


class _CommitAcknowledgementLostSession(Session):
    """Commit durably, then emulate a connection-level lost acknowledgement."""

    def commit(self) -> None:
        super().commit()
        if self.info.setdefault("commit_acknowledgement_lost", True):
            self.info["commit_acknowledgement_lost"] = False
            raise ConnectionError("injected PostgreSQL COMMIT acknowledgement loss")


def _required_path(name: str) -> Path:
    raw = os.environ.get(name, "")
    if not raw:
        raise RuntimeError(f"missing integration worker path: {name}")
    path = Path(raw)
    if not path.is_absolute():
        raise RuntimeError(f"integration worker path must be absolute: {name}")
    return path


__all__ = [
    "dispatch_commit_ack_loss_envelope",
    "dispatch_production_envelope",
]
