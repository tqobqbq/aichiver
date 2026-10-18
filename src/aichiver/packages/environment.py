"""One package call's host transaction borrowing the application's shared resources."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse, ProcessUrlRequest, ProcessUrlResult

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.db.models import ApexDomain, GetUrlState
from aichiver.db.enums import ApexDomainStatus
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.context.archive import DirectArchive
from aichiver.packages.context.base import DatabaseSession, DirectOperationContext
from aichiver.packages.context.controls import DirectPeriodicControl
from aichiver.packages.context.packages import DirectPackages
from aichiver.packages.context.parent import OperationLearning, PackageAdmission, foreign_admission
from aichiver.packages.context.urls import DirectUrls
from aichiver.packages.contracts import (
    CallObservations,
    FetchFailureObservation,
    FetchSuccessObservation,
    Invocation,
    PackageContractError,
    PackageUnavailable,
)
from aichiver.packages.failures import exception_error_kind
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.page_reward import PageRewardObservation
from aichiver.url_identity import canonical_wire_url

if TYPE_CHECKING:
    from aichiver.packages.cell import RunCancellation

_logger = logging.getLogger(__name__)


class ProductionRunEnvironment:
    """One call's host transaction and scratch directory borrowing shared clients."""

    def __init__(
        self,
        snapshot: RuntimeSnapshot,
        *,
        runtime: object,
        session_factory: Callable[[], Session],
        layout: PackageLayout,
        http: DirectHttpClient,
        browser: DirectBrowserClient,
        storage: LocalArtifactStorage,
        url_blacklist: object,
        page_rewards: Callable[[Session, tuple[int, ...]], tuple[PageRewardObservation | None, ...]],
        learning: object | None = None,
        reserve_http: Callable[[str, float | None], float | None] | None = None,
        rate_limit_windows: tuple[tuple[int, int], ...] | None = None,
        observe_capture: Callable[..., None] | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.runtime = runtime
        self.session_factory = session_factory
        self.layout = layout
        self.http = http
        self.browser = browser
        self.storage = storage
        self.url_blacklist = url_blacklist
        self.page_rewards = page_rewards
        self.learning_runtime = learning
        self.reserve_http = reserve_http
        self.rate_limit_windows = rate_limit_windows
        self.observe_capture = observe_capture
        self._outcome = "completed"
        # The running call's driver connection; the supervisor thread may cancel it.
        self._connection_lock = Lock()
        self._connection = None

    def after_call(self, result: object) -> None:
        if type(result) is ProcessUrlResult:
            self._outcome = result.outcome

    @contextmanager
    def operation(
        self,
        invocation: Invocation,
        cancellation: RunCancellation,
        admit: Callable[[list[str]], list[bool]],
        observations: CallObservations,
    ) -> Iterator[DirectOperationContext]:
        learning = OperationLearning(self.learning_runtime, cancellation.deadline)
        def reserve(url: str) -> float | None:
            # Politeness cannot be bypassed by composing a runtime without a throttle.
            if self.reserve_http is None:
                raise PackageContractError("HTTP quota backend is unavailable")
            return self.reserve_http(url, cancellation.deadline)

        with (
            self.http.operation(cancellation, reserve_request=reserve),
            self.browser.operation(cancellation),
            self.session_factory() as session,
            TemporaryDirectory(prefix="aichiver-package-call-") as scratch,
        ):
            session.begin()
            with self._connection_lock:
                self._connection = session.connection().connection.driver_connection
            try:
                context, urls, source_url_id = self._context(
                    session, invocation, Path(scratch), cancellation, admit, learning, observations,
                )
                yield context
                # The Cell has transferred the return value before leaving this scope.
                cancellation.raise_if_cancelled()
                if invocation.commit:
                    if invocation.entry == "lifecycle" and invocation.kwargs:
                        _activate(session, self.snapshot, invocation.kwargs)
                    with cancellation.commit_scope():
                        self._settle(session.commit)
                    observations.committed_fetch_success = self._fetch_success
                else:
                    self._settle(session.rollback)
            except BaseException:
                self._settle(session.rollback)
                raise
            if invocation.commit:
                self._publish_discovery(urls, source_url_id)

    def _settle(self, finish: Callable[[], None]) -> None:
        # Release the connection for cancellation before it returns to the pool.
        with self._connection_lock:
            try:
                finish()
            finally:
                self._connection = None

    def _context(
        self,
        session: Session,
        invocation: Invocation,
        scratch: Path,
        cancellation: RunCancellation,
        admit: Callable[[list[str]], list[bool]],
        learning: OperationLearning,
        observations: CallObservations,
    ) -> tuple[DirectOperationContext, DirectUrls, int | None]:
        package_id = self.snapshot.package_id
        request = invocation.kwargs.get("request")
        if type(request) is not ProcessUrlRequest:
            request = None
        apex_id = request.apex_domain_id if request is not None else invocation.kwargs.get("apex_id")
        if apex_id is not None and invocation.entry != "lifecycle":
            available = session.scalar(select(ApexDomain.id).where(
                ApexDomain.id == apex_id,
                ApexDomain.status == ApexDomainStatus.ACTIVE,
                ApexDomain.site_ai_package_waiting.is_(False),
            ))
            if available is None:
                raise PackageUnavailable("site is paused or awaiting authoring")
        source_url_id = None if request is None else request.url_id
        self._fetch_success: FetchSuccessObservation | None = None
        self._source_capture_id: int | None = None

        def archive_stored(response, result) -> None:
            if request is not None and response.request_method == "GET" and canonical_wire_url(response.requested_url) == request.url:
                self._source_capture_id = result.capture.id

        def fetch_observation(response: FetchedResponse) -> None:
            if request is None:
                return
            if response.request_method != "GET" or canonical_wire_url(response.requested_url) != request.url:
                raise ValueError("fetch observation belongs to another request")
            now = datetime.now(UTC).replace(microsecond=0)
            observations.fetch_failure = None
            session.execute(
                update(GetUrlState).where(GetUrlState.url_id == request.url_id).values(
                    last_fetch_attempted_at=now, last_fetch_success_at=now,
                    last_http_status=response.status_code, last_fetch_error_kind=None,
                )
            )
            self._fetch_success = FetchSuccessObservation(request.url_id, now, response.status_code)

        def fetch_failure(requested_url: str, failure: BaseException) -> None:
            if request is None:
                return
            if canonical_wire_url(requested_url) != request.url:
                raise ValueError("fetch failure belongs to another request")
            observations.fetch_failure = FetchFailureObservation(
                url_id=request.url_id,
                attempted_at=datetime.now(UTC).replace(microsecond=0),
                error_kind=exception_error_kind(failure),
            )

        admission = PackageAdmission(
            package_id, admit_local=admit,
            admit_foreign=foreign_admission(self.runtime, cancellation.deadline),
        )
        urls = DirectUrls(
            session, packages=admission, learning=learning, current_url_id=source_url_id,
            page_reward_resolver=lambda ids: self.page_rewards(session, ids),
        )
        observe = self.observe_capture
        context = DirectOperationContext(
            db=DatabaseSession(session),
            http=self.http,
            browser=self.browser,
            archive=DirectArchive(
                session, storage=self.storage,
                on_stored=archive_stored,
                capture_observer=None if observe is None else partial(
                    observe, vocabulary=lambda: learning.status_lineage().keyword_matcher,
                ),
            ),
            learning=learning,
            urls=urls,
            periodic=DirectPeriodicControl(session, package_id),
            url_blacklist=self.url_blacklist,
            packages=DirectPackages(session, admission=admission),
            store_artifact=lambda data: store_artifact(session, data, storage=self.storage).id,
            scratch=scratch,
            resources=self.layout.package_resources(package_id),
            stage_fetch_observation=fetch_observation,
            stage_fetch_failure=fetch_failure,
            cancellation=cancellation,
            rate_limits=DirectRateLimits(session, self.rate_limit_windows),
        )
        return context, urls, source_url_id

    def _publish_discovery(self, urls: DirectUrls, source_url_id: int | None) -> None:
        fast_url_ids = urls.take_fast_url_ids()
        feedbacks = urls.take_selected_feedbacks()
        summaries = urls.take_discovery_summaries()
        observation = urls.take_page_reward_observation()
        if self.learning_runtime is None or (
            source_url_id is None and not fast_url_ids and not feedbacks and not summaries
        ):
            return
        try:
            self.learning_runtime.submit_discovery(
                source_url_id, fast_url_ids, feedbacks, summaries,
                page_reward_observation=observation,
                summaries_complete=urls.discovery_summaries_complete,
                outcome=self._outcome,
                source_capture_id=self._source_capture_id,
            )
        except Exception:
            # Learning/queue state is losable. A failed ingress cannot undo COMMIT
            # or turn the already committed package result into a failed call.
            _logger.exception("post-commit discovery ingress failed")

    def cancel(self) -> None:
        """Interrupt a running SQL statement without closing another run's pool."""
        with self._connection_lock:
            if self._connection is not None:
                self._connection.cancel()


def _activate(session: Session, snapshot: RuntimeSnapshot, intent: Mapping[str, object]) -> None:
    """Write activation facts into the lifecycle's own root transaction (no COMMIT here)."""
    from aichiver.authoring.store import AuthoringJobRepository

    package = AuthoringJobRepository(session).activate(
        intent["job_id"], intent["claim_epoch"], package_id=snapshot.package_id, commit_oid=snapshot.revision,
    )
    # The workflow parsed this declaration from the reviewed immutable snapshot.
    package.frontend_registered_name = intent["frontend_name"]
    session.flush()


__all__ = ["ProductionRunEnvironment"]
