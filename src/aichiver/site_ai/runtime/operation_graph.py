"""Operation-local direct context and settlement graph construction."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.page_reward import AuthoritativePageRewardResolver
from aichiver.site_ai.package.layout import (
    PackageLayout,
    default_package_layout,
    package_id,
)
from aichiver.site_ai.runtime.context.archive import DirectArchive
from aichiver.site_ai.runtime.context.base import (
    DirectContextDependencies,
    RouteIdentity,
)
from aichiver.site_ai.runtime.context.browser import DirectBrowserClient
from aichiver.site_ai.runtime.context.controls import (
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
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    FastFeedbackLeasePort,
    LearningRpcProxy,
    ReadOnlyLearningFacade,
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
    current_learning_proxy,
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
    ValidationOperation,
)
from aichiver.site_ai.runtime.protocol.services import OperationServices
from aichiver.site_ai.runtime.settlement.driver import SettlementDriver
from aichiver.site_ai.runtime.snapshots import (
    CurrentPackageSnapshots,
    FrontendActionResolver,
)
from aichiver.site_ai.runtime.validation import ExactSnapshotResolver
from aichiver.storage.shared import store_artifact
from aichiver.storage.artifacts import ArtifactByteStorage
from aichiver.storage.factory import ArtifactStorageProvider, build_artifact_storage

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
    url_blacklist: object,
    prepare_session: SessionPreparer | None = None,
    learning_proxy: LearningRpcProxy | None = None,
    page_reward_resolver: AuthoritativePageRewardResolver | None = None,
    resource_layout: PackageLayout | None = None,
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
    if not callable(getattr(url_blacklist, "matches", None)):
        raise TypeError("url_blacklist must define matches()")
    if prepare_session is not None and not callable(prepare_session):
        raise TypeError("prepare_session must be callable or None")
    if resource_layout is not None and type(resource_layout) is not PackageLayout:
        raise TypeError("resource_layout must be PackageLayout or None")
    if page_reward_resolver is not None and not callable(
        getattr(
            page_reward_resolver,
            "resolve_authoritative_page_rewards",
            None,
        )
    ):
        raise TypeError("page_reward_resolver does not implement its port")
    if learning_proxy is not None and type(learning_proxy) is not LearningRpcProxy:
        raise TypeError("learning_proxy must be LearningRpcProxy or None")
    raw_learning = (
        current_learning_proxy() if learning_proxy is None else learning_proxy
    )
    if raw_learning is None:
        operation_learning = UNAVAILABLE_LEARNING
        feedback_leases = UNAVAILABLE_FAST_FEEDBACK_LEASES
    else:
        operation_learning = ReadOnlyLearningFacade(raw_learning)
        feedback_leases = FastFeedbackLeasePort(raw_learning)

    session = session_factory()
    if not isinstance(session, Session):
        raise TypeError("session_factory must return a SQLAlchemy Session")

    scratch: TemporaryDirectory[str] | None = None
    http: DirectHttpClient | None = None
    browser: DirectBrowserClient | None = None
    storage = ArtifactStorageProvider(build_artifact_storage)
    try:
        # Resource initialization is part of operation construction.  Keep it
        # inside the cleanup boundary so an unsafe/missing state directory
        # cannot strand the already-open root Session or validation scratch.
        scratch = TemporaryDirectory(prefix="aichiver-site-ai-operation-")
        validation_resources = Path(scratch.name) / "resources"
        validation_resources.mkdir(mode=0o700)
        package_layout = resource_layout
        if type(envelope.request) is not ValidationOperation:
            if package_layout is None:
                package_layout = default_package_layout()
            package_layout.ensure_directories()
        if prepare_session is not None:
            prepare_session(session, envelope)
        http = DirectHttpClient()
        browser = DirectBrowserClient()
        archive = DirectArchive(
            session,
            http=http,
            artifact_storage=storage.get,
        )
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
            learning=operation_learning,
            feedback_leases=feedback_leases,
            current_url_id=current_url_id,
            page_reward_resolver=page_reward_resolver,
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
        def package_resources(selected_package_id: int) -> Path:
            package = package_id(selected_package_id)
            if type(envelope.request) is ValidationOperation:
                root = validation_resources / str(package)
                root.mkdir(mode=0o700, parents=False, exist_ok=True)
                try:
                    metadata = root.lstat()
                except OSError as exc:
                    raise RuntimeError("package resource root is unavailable") from exc
                if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(
                    metadata.st_mode
                ):
                    raise RuntimeError("package resource root is unavailable")
                root.chmod(0o700)
                return root
            if package_layout is None:
                raise RuntimeError("package resource layout is unavailable")
            return package_layout.ensure_package_resources(package)

        contexts = DirectContextFactory(
            DirectContextDependencies(
                session=session,
                http=http,
                browser=browser,
                archive=archive,
                learning=operation_learning,
                urls=urls,
                periodic=_UnboundControl(),
                url_blacklist=url_blacklist,
                packages=packages,
                store_artifact=lambda data, content_type=None: _store_artifact(
                    session,
                    data,
                    content_type,
                    storage=storage.get(),
                ),
                scratch=Path(scratch.name),
                resources_factory=package_resources,
                apex_resolver=lambda apex_id: _resolve_apex(session, apex_id),
                stage_fetch_observation=settlements.stage_fetch_observation,
                stage_fetch_failure=settlements.stage_fetch_failure,
                periodic_factory=periodic,
            )
        )
        contexts_cell["value"] = contexts

        frontend_resolver = FrontendCurrentnessResolver(
            session,
            current_packages,
            FrontendReleaseRepository(),
        )
        snapshots = snapshot_resolver(session, frontend_resolver)
        resources = _OperationResources(
            http=http,
            browser=browser,
            scratch=scratch,
        )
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
            ("browser close", None if browser is None else browser.close),
            ("HTTP close", None if http is None else http.close),
            ("scratch cleanup", None if scratch is None else scratch.cleanup),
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
    before = session.execute(
        select(
            SiteAiPackage.is_active,
            SiteAiPackage.current_commit_oid,
        ).where(SiteAiPackage.id == package_id)
    ).one_or_none()
    if before is None or before.is_active is not True:
        raise LivePackageUnavailable("live package is missing, inactive, or updating")
    observed = current_packages.current(package_id)
    if observed.package_id != package_id:
        raise PackageSnapshotError("live release resolver returned another package")
    after = session.execute(
        select(
            SiteAiPackage.is_active,
            SiteAiPackage.current_commit_oid,
        ).where(SiteAiPackage.id == package_id)
    ).one_or_none()
    if (
        after is None
        or after.is_active is not True
        or after.current_commit_oid != before.current_commit_oid
        or (package_id != 0 and observed.revision != after.current_commit_oid)
    ):
        raise LivePackageUnavailable("live package changed state while pinning")
    return PackageSnapshot(
        package_id=package_id,
        source=observed.source,
        revision=observed.revision,
        kind="live",
    )


class _UnboundControl:
    """Fail loudly if a context bypasses its identity-bound factory."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"direct control {name!r} was not bound to a package")


@dataclass(slots=True)
class _OperationResources:
    http: DirectHttpClient
    browser: DirectBrowserClient
    scratch: TemporaryDirectory[str]

    def close(self) -> None:
        failure: BaseException | None = None
        for label, cleanup in (
            ("browser", self.browser.close),
            ("HTTP", self.http.close),
            ("scratch", self.scratch.cleanup),
        ):
            try:
                cleanup()
            except BaseException as exc:
                if failure is None:
                    failure = exc
                else:
                    failure.add_note(f"{label} cleanup also failed: {exc}")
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
    *,
    storage: ArtifactByteStorage,
) -> int:
    if type(data) is not bytes:
        raise TypeError("artifact data must be bytes")
    if content_type is not None and not isinstance(content_type, str):
        raise TypeError("artifact content_type must be text or None")
    artifact = store_artifact(
        session,
        data,
        content_type,
        storage=storage,
    )
    return int(artifact.id)


__all__ = [
    "SessionFactory",
    "SettlementDriverFactory",
    "build_operation_service_graph",
]
