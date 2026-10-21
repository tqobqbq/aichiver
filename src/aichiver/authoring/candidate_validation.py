"""Run an authoring checkpoint through the ordinary rollback package lifecycle."""
from contextlib import ExitStack
from pathlib import Path

from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.config import Settings
from aichiver.db.session import build_session_factory
from aichiver.packages.factory import build_host_resources, production_environment_factory
from aichiver.packages.layout import default_package_layout
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.source.current import CurrentReleaseReader
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.contracts import ValidationReport
from aichiver.packages.source.repository import PackageRepository


def validate_candidate(root: Path, package_id: int, settings: Settings) -> ValidationReport:
    """Validate local source without submitting, activating or committing its SQL.

    The caller must wait for this check before editing source or running other SQL
    trials. Files, HTTP requests and quota reservations remain external effects,
    exactly as in submission validation. The optional learning service is absent.
    """
    with ExitStack() as cleanup:
        engine, sessions = build_session_factory(settings.database_url, owner_role=settings.database_owner_role)
        cleanup.callback(engine.dispose)
        layout = default_package_layout(settings)
        exports = CommitExportStore(layout, PackageRepository(layout))
        current = CurrentReleaseReader(layout, exports, sessions)
        resources = build_host_resources(session_factory=sessions, layout=layout, settings=settings)
        cleanup.callback(resources.close)
        throttle = PostgresApexThrottle(
            engine=engine, windows=settings.crawl_apex_rate_limit_windows,
            lock_timeout_seconds=settings.crawl_apex_rate_limit_lock_timeout_seconds,
        )
        runtime = PackageRuntime(
            current.current, environment_factory=production_environment_factory(resources, throttle=throttle),
        )
        cleanup.callback(runtime.close)
        return runtime.validate(RuntimeSnapshot(package_id, root.resolve(), "authoring-checkpoint"))
