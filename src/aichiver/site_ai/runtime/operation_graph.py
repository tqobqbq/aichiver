"""Operation-local direct context and settlement graph construction."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.site_ai.extensions.blacklist import DirectUrlBlacklist
from aichiver.site_ai.runtime.context.archive import DirectArchive
from aichiver.site_ai.runtime.context.base import (
    DirectContextDependencies,
    RouteIdentity,
)
from aichiver.site_ai.runtime.context.browser import DirectBrowserClient
from aichiver.site_ai.runtime.context.controls import (
    DirectFrontendRegistration,
    DirectPeriodicControl,
    PeriodicMutationOverlay,
)
from aichiver.site_ai.runtime.context.factory import DirectContextFactory
from aichiver.site_ai.runtime.context.http import DirectHttpClient
from aichiver.site_ai.runtime.context.packages import DirectPackages
from aichiver.site_ai.runtime.context.urls import DirectUrls, TargetApexIdentity
from aichiver.site_ai.runtime.frontend import (
    FrontendCurrentnessResolver,
    FrontendReleaseRepository,
)
from aichiver.site_ai.runtime.package_registry import (
    LivePackageUnavailable,
    PackageRegistry,
    PackageSnapshot,
    PackageSnapshotError,
)
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
)
from aichiver.site_ai.runtime.protocol.services import OperationServices
from aichiver.site_ai.runtime.settlement.driver import SettlementDriver
from aichiver.site_ai.runtime.snapshots import (
    CurrentPackageSnapshots,
    FrontendActionResolver,
)
from aichiver.site_ai.runtime.validation import ExactSnapshotResolver
from aichiver.storage.shared import store_artifact


SessionFactory = Callable[[], Session]
SessionPreparer = Callable[[Session, OperationEnvelope], None]
SnapshotResolverFactory = Callable[
    [Session, FrontendActionResolver],
    ExactSnapshotResolver,
]
PeriodicOverlayReader = Callable[[], PeriodicMutationOverlay | None]
SettlementDriverFactory = Callable[
    [Session, DirectUrls, PeriodicOverlayReader],
    SettlementDriver,
]


def build_operation_service_graph(
    envelope: OperationEnvelope,
    *,
    current_packages: CurrentPackageSnapshots,
    session_factory: SessionFactory,
    snapshot_resolver: SnapshotResolverFactory,
    settlement_driver: SettlementDriverFactory,
    prepare_session: SessionPreparer | None = None,
) -> OperationServices:
    """Create one disposable graph without owning source-governance state."""

    if type(envelope) is not OperationEnvelope:
        raise TypeError("envelope must be OperationEnvelope")
    if type(current_packages) is not CurrentPackageSnapshots:
        raise TypeError("current_packages must be CurrentPackageSnapshots")
    if not callable(session_factory):
        raise TypeError("session_factory must be callable")
    if not callable(snapshot_resolver):
        raise TypeError("snapshot_resolver must be callable")
    if not callable(settlement_driver):
        raise TypeError("settlement_driver must be callable")
    if prepare_session is not None and not callable(prepare_session):
        raise TypeError("prepare_session must be callable or None")

    session = session_factory()
    if not isinstance(session, Session):
        raise TypeError("session_factory must return a SQLAlchemy Session")

    scratch = TemporaryDirectory(prefix="aichiver-site-ai-operation-")
    http: DirectHttpClient | None = None
    try:
        if prepare_session is not None:
            prepare_session(session, envelope)
        http = DirectHttpClient()
        browser = DirectBrowserClient()
        archive = DirectArchive(session, http=http)
        blacklist = DirectUrlBlacklist(session)
        registry = PackageRegistry(
            lambda package_id: _live_snapshot(
                session,
                current_packages,
                package_id,
            )
        )

        contexts_cell: dict[str, DirectContextFactory] = {}

        def route_context(identity: RouteIdentity) -> object:
            contexts = contexts_cell.get("value")
            if contexts is None:
                raise RuntimeError("direct context graph is not initialized")
            return contexts.route(identity)

        packages = DirectPackages(
            session,
            registry=registry,
            route_context_factory=route_context,
        )

        def target_context(identity: TargetApexIdentity) -> object:
            return route_context(
                RouteIdentity(
                    package_id=identity.package_id,
                    apex_domain_id=identity.apex_domain_id,
                    apex_hostname=identity.apex_hostname,
                )
            )

        current_url_id = (
            envelope.request.selection.url_id
            if type(envelope.request) is ProcessUrlOperation
            else None
        )
        urls = DirectUrls(
            session,
            packages=registry,
            target_context_factory=target_context,
            current_url_id=current_url_id,
        )

        periodic_controls: dict[int, DirectPeriodicControl] = {}
        current_selection = (
            envelope.request.selection
            if type(envelope.request) is PeriodicOperation
            else None
        )

        def periodic(identity: RouteIdentity) -> DirectPeriodicControl:
            control = periodic_controls.get(identity.package_id)
            if control is None:
                control = DirectPeriodicControl(
                    session,
                    identity.package_id,
                    periodic_selection=current_selection,
                )
                periodic_controls[identity.package_id] = control
            return control

        frontend_controls: dict[int, DirectFrontendRegistration] = {}

        def frontend(identity: RouteIdentity) -> DirectFrontendRegistration:
            control = frontend_controls.get(identity.package_id)
            if control is None:
                control = DirectFrontendRegistration(session, identity.package_id)
                frontend_controls[identity.package_id] = control
            return control

        def current_periodic_overlay() -> PeriodicMutationOverlay | None:
            if current_selection is None:
                return None
            mutations = tuple(
                mutation
                for package_id in sorted(periodic_controls)
                for mutation in periodic_controls[package_id].staged_mutations
            )
            return PeriodicMutationOverlay(current_selection, mutations)

        settlements = settlement_driver(
            session,
            urls,
            current_periodic_overlay,
        )
        contexts = DirectContextFactory(
            DirectContextDependencies(
                session=session,
                http=http,
                browser=browser,
                archive=archive,
                urls=urls,
                periodic=_UnboundControl(),
                frontend=_UnboundControl(),
                url_blacklist=blacklist,
                packages=packages,
                store_artifact=lambda data, content_type=None: _store_artifact(
                    session,
                    data,
                    content_type,
                ),
                scratch=Path(scratch.name),
                apex_resolver=lambda apex_id: _resolve_apex(session, apex_id),
                stage_fetch_observation=settlements.stage_fetch_observation,
                periodic_factory=periodic,
                frontend_factory=frontend,
            )
        )
        contexts_cell["value"] = contexts

        frontend_resolver = FrontendCurrentnessResolver(
            session,
            current_packages,
            FrontendReleaseRepository(),
        )
        snapshots = snapshot_resolver(session, frontend_resolver)
        resources = _OperationResources(http=http, scratch=scratch)
        return OperationServices(
            session=session,
            registry=registry,
            contexts=contexts,
            settlements=settlements,
            snapshots=snapshots,
            close_resources=resources.close,
        )
    except BaseException as failure:
        for label, cleanup in (
            ("Session close", session.close),
            ("HTTP close", None if http is None else http.close),
            ("scratch cleanup", scratch.cleanup),
        ):
            if cleanup is None:
                continue
            try:
                cleanup()
            except BaseException as cleanup_failure:
                failure.add_note(f"{label} also failed: {cleanup_failure}")
        raise


def _live_snapshot(
    session: Session,
    current_packages: CurrentPackageSnapshots,
    package_id: int,
) -> PackageSnapshot:
    active = session.scalar(
        select(SiteAiPackage.is_active).where(SiteAiPackage.id == package_id)
    )
    if active is not True:
        raise LivePackageUnavailable("live package is missing, inactive, or updating")
    observed = current_packages.current(package_id)
    if observed.package_id != package_id:
        raise PackageSnapshotError("live release resolver returned another package")
    if (
        session.scalar(
            select(SiteAiPackage.is_active).where(SiteAiPackage.id == package_id)
        )
        is not True
    ):
        raise LivePackageUnavailable("live package changed state while pinning")
    return PackageSnapshot(
        package_id=package_id,
        source=observed.source,
        digest=observed.digest,
        kind="live",
        commit_oid=observed.commit_oid,
    )


class _UnboundControl:
    """Fail loudly if a context bypasses its identity-bound factory."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"direct control {name!r} was not bound to a package")


@dataclass(slots=True)
class _OperationResources:
    http: DirectHttpClient
    scratch: TemporaryDirectory[str]

    def close(self) -> None:
        failure: BaseException | None = None
        try:
            self.http.close()
        except BaseException as exc:
            failure = exc
        try:
            self.scratch.cleanup()
        except BaseException as exc:
            if failure is None:
                failure = exc
            else:
                failure.add_note(f"scratch cleanup also failed: {exc}")
        if failure is not None:
            raise failure


def _resolve_apex(session: Session, apex_id: int) -> RouteIdentity:
    row = session.execute(
        select(
            ApexDomain.id,
            ApexDomain.site_ai_package_id,
            ApexDomain.apex_hostname,
            ApexDomain.status,
        ).where(ApexDomain.id == apex_id)
    ).one_or_none()
    if row is None:
        raise LookupError(f"apex does not exist: {apex_id}")
    if row.status != ApexDomainStatus.ACTIVE:
        raise LookupError(f"apex is not active: {apex_id}")
    return RouteIdentity(
        package_id=int(row.site_ai_package_id),
        apex_domain_id=int(row.id),
        apex_hostname=str(row.apex_hostname),
    )


def _store_artifact(
    session: Session,
    data: object,
    content_type: object,
) -> int:
    if type(data) is not bytes:
        raise TypeError("artifact data must be bytes")
    if content_type is not None and not isinstance(content_type, str):
        raise TypeError("artifact content_type must be text or None")
    artifact = store_artifact(session, data, content_type)
    return int(artifact.id)


__all__ = [
    "SessionFactory",
    "SettlementDriverFactory",
    "build_operation_service_graph",
]
