"""A package call's durable SDK stages borrowing the application's shared resources."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from functools import partial
from copy import copy
import logging
from pathlib import Path
import shutil
from tempfile import gettempdir
from uuid import uuid4
from threading import Lock
from typing import TYPE_CHECKING

from sqlalchemy import update
from sqlalchemy.orm import Session

from site_package_sdk import FetchRequest, FetchedResponse, ProcessUrlRequest, ProcessUrlResult
from site_package_sdk.http import FetchError

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.crawl.blacklist import ApexBlacklist
from aichiver.db.models import GetUrlState
from aichiver.db.enums import GetUrlErrorKind
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.context.archive import DirectArchive
from aichiver.packages.context.auth import DirectAuth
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
    PackageCallCancelled,
    PackageContractError,
    PackageDraining,
    PackageRevisionChanged,
    PackageSettlementFailed,
    PackageUnavailable,
)
from aichiver.packages.failure_receipts import FailureReceipt, persist_failure_receipts
from aichiver.packages.failures import exception_error_kind
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.stages import OperationStages
from aichiver.page_reward import PageRewardObservation
from aichiver.url_identity import canonical_wire_url

if TYPE_CHECKING:
    from aichiver.packages.cell import RunCancellation

_logger = logging.getLogger(__name__)


class ProductionRunEnvironment:
    """Short runtime stages; validation and activation retain one atomic transaction."""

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
        self.page_rewards = page_rewards
        self.learning_runtime = learning
        self.reserve_http = reserve_http
        self.rate_limit_windows = rate_limit_windows
        self.observe_capture = observe_capture
        self._outcome = "completed"
        # The running call's driver connection; the supervisor thread may cancel it.
        self._connection_lock = Lock()
        self._connection = None
        self._children = []
        self._children_lock = Lock()
        self._is_child = False

    def fork(self):
        child = copy(self)
        child._connection_lock = Lock()
        child._connection = None
        child._is_child = True
        child._parent = self
        child._urls = None
        child._children = []
        child._children_lock = Lock()
        return child

    def join(self, child, child_observations, observations):
        with self._children_lock:
            if child._urls is not None:
                self._children.append(child)
            observations.failure_count_owned |= child_observations.failure_count_owned
            if child_observations.fetch_failure is not None:
                observations.fetch_failure = child_observations.fetch_failure
            if child_observations.committed_fetch_success is not None:
                observations.committed_fetch_success = child_observations.committed_fetch_success

    def after_call(self, result: object) -> object:
        if type(result) is ProcessUrlResult:
            if result.page is not None:
                from aichiver.crawl.analysis import process_page

                result, self._page_features = process_page(self._active_context, self._request, result)
            self._outcome = result.outcome
        return result

    @contextmanager
    def operation(
        self,
        invocation: Invocation,
        cancellation: RunCancellation,
        admit: Callable[[list[str]], list[bool]],
        observations: CallObservations,
    ) -> Iterator[DirectOperationContext]:
        learning = OperationLearning(self.learning_runtime, cancellation.deadline)
        self._children = []
        self._outcome = "completed"
        self._page_features = None
        self._request = invocation.kwargs.get("request")
        # Keep only root attempt identities after settlement, not child bodies.
        self._root_failed_attempts = self._parent._root_failed_attempts if self._is_child else set()
        self._pending_receipts: list[FailureReceipt] = []
        self._stored_attempts = self._parent._stored_attempts if self._is_child else {}
        self._last_response: FetchedResponse | None = None
        capture_request = _capture_request(invocation)
        records_failures = invocation.commit and invocation.entry not in {"lifecycle", "admission"}
        def reserve(url: str) -> float | None:
            # Politeness cannot be bypassed by composing a runtime without a throttle.
            if self.reserve_http is None:
                raise PackageContractError("HTTP quota backend is unavailable")
            return self.reserve_http(url, cancellation.deadline)

        def received(response: FetchedResponse) -> None:
            # Retain POST and custom-pipeline bytes too, before parsing can fail.
            if capture_request is not None and _matches_request(response, capture_request):
                self._last_response = response
                if self._is_child:
                    self._parent._last_response = response

        with (
            self.http.operation(
                cancellation, reserve_request=reserve, on_response=received,
                # Every URL caller can defer without occupying its package Cell.
                wait_for_quota=not (invocation.entry == "router" and invocation.function_name == "process_url"),
            ),
            self.browser.operation(cancellation),
            self.session_factory() as session,
            (nullcontext(self._parent._active_context.scratch) if self._is_child else
             _scratch_path()) as scratch,
        ):
            try:
                context, urls, source_url_id = self._context(
                    session, invocation, scratch, cancellation, admit, learning, observations,
                )
                self._active_context = context
                self._urls = urls
                def connect():
                    connection = session.connection().connection.driver_connection
                    with self._connection_lock:
                        self._connection = connection
                    cancellation.raise_if_cancelled()

                def committed():
                    observations.committed_fetch_success = self._fetch_success
                    if records_failures:
                        self._persist_failures(capture_request, observations)

                def rolled_back():
                    self._fetch_success = observations.committed_fetch_success
                    self._source_capture_id = None
                    urls.discard_pending_feedback()

                context.stages = OperationStages(
                    session, cancellation,
                    atomic=not invocation.commit or invocation.entry in {"lifecycle", "admission"},
                    connect=connect, settle=self._settle,
                    committed=committed, rolled_back=rolled_back,
                )
                yield context
                # The Cell has transferred the return value before leaving this scope.
                cancellation.raise_if_cancelled()
                context.stages.check_finished()
                if invocation.commit:
                    if invocation.entry == "lifecycle" and invocation.kwargs:
                        _activate(session, self.snapshot, invocation.kwargs)
                    with cancellation.commit_scope():
                        if session.in_transaction():
                            self._settle(session.commit)
                    observations.committed_fetch_success = self._fetch_success
                else:
                    self._settle(session.rollback)
            except BaseException as failure:
                self._settle(session.rollback)
                if (records_failures and capture_request is not None
                        and _attempt_key(self._last_response) not in self._root_failed_attempts
                        and isinstance(failure, Exception) and not isinstance(
                    failure, (PackageCallCancelled, PackageDraining,
                              PackageUnavailable, PackageRevisionChanged, PackageSettlementFailed, RateLimitDeferred),
                )):
                    response = self._last_response
                    if response is not None and not _matches_request(response, capture_request):
                        response = None
                    self._stage_receipt(capture_request, exception_error_kind(failure), str(failure), response)
                raise
            finally:
                if records_failures:
                    self._persist_failures(capture_request, observations)
                if not self._is_child:
                    self._root_failed_attempts.clear()
                    self._stored_attempts.clear()
                self._pending_receipts.clear()
                self._last_response = None
            if invocation.commit and not self._is_child:
                self._publish_discovery(urls, source_url_id)

    def _stage_receipt(self, request, kind, message, response):
        receipt = FailureReceipt(
            request, kind, message, response, datetime.now(UTC),
            capture=self._stored_attempts.pop(_attempt_key(response), None),
        )
        self._pending_receipts.append(receipt)

    def _persist_failures(self, request, observations):
        if not self._pending_receipts:
            return
        # A child receipt never owns the selected root's fallback counter.
        if request is None or any(_same_request(r.request, request) for r in self._pending_receipts):
            observations.failure_count_owned = True
        receipts, self._pending_receipts = self._pending_receipts, []
        try:
            persist_failure_receipts(self.session_factory, storage=self.storage, receipts=receipts)
        except Exception as failure:
            # The commit acknowledgement may have been lost. Never replay these receipts.
            raise PackageSettlementFailed("failed to settle capture receipts") from failure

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
        capture_request = _capture_request(invocation)
        request = invocation.kwargs.get("request")
        if type(request) is not ProcessUrlRequest or request.method != "GET":
            request = None
        source_url_id = None if request is None else request.url_id
        self._fetch_success: FetchSuccessObservation | None = None
        self._source_capture_id: int | None = None

        def archive_stored(response, result) -> None:
            if result.created:
                self._stored_attempts[_attempt_key(response)] = result.capture
            if capture_request is not None and _matches_request(response, capture_request):
                self._last_response = response
            if request is not None and response.request_method == "GET" and canonical_wire_url(response.requested_url) == request.url:
                self._source_capture_id = result.capture.id

        def fetch_observation(response: FetchedResponse) -> None:
            self._last_response = response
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
            self._last_response = failure.partial_response if isinstance(failure, FetchError) else None
            if request is None:
                return
            if canonical_wire_url(requested_url) != request.url:
                raise ValueError("fetch failure belongs to another request")
            observations.fetch_failure = FetchFailureObservation(
                url_id=request.url_id,
                attempted_at=datetime.now(UTC).replace(microsecond=0),
                error_kind=exception_error_kind(failure),
            )

        def stage_failure(
            fetch: FetchRequest, *, error_kind: str, error_message: str | None = None,
            response: FetchedResponse | None = None,
        ) -> None:
            if invocation.entry == "admission":
                raise PackageContractError("admission does not support acquisition failure receipts")
            kind = GetUrlErrorKind(error_kind)
            if response is not None and (
                canonical_wire_url(fetch.url) != canonical_wire_url(response.requested_url)
                or fetch.method != response.request_method
            ):
                raise ValueError("failure response belongs to another request")
            if capture_request is not None and _same_request(fetch, capture_request):
                self._last_response = response
                self._root_failed_attempts.add(_attempt_key(response))
            self._stage_receipt(fetch, kind, error_message, response)
            if (request is not None and fetch.method == "GET"
                    and canonical_wire_url(fetch.url) == request.url
                    and kind in {GetUrlErrorKind.NETWORK_ERROR, GetUrlErrorKind.TIMEOUT}):
                observations.fetch_failure = FetchFailureObservation(
                    request.url_id, datetime.now(UTC).replace(microsecond=0), kind,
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
            auth=DirectAuth(session),
            http=self.http,
            browser=self.browser,
            archive=DirectArchive(
                session, storage=self.storage,
                on_stored=archive_stored,
                on_failure=stage_failure,
                capture_observer=None if observe is None else partial(
                    observe, vocabulary=lambda: learning.status_lineage().keyword_matcher,
                ),
            ),
            learning=learning,
            urls=urls,
            periodic=DirectPeriodicControl(session, package_id),
            url_blacklist=ApexBlacklist(session),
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
        for child in self._children:
            urls.absorb(child._urls)
            if child._source_capture_id is not None:
                self._source_capture_id = child._source_capture_id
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
                source_page_features=self._page_features,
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


@contextmanager
def _scratch_path() -> Iterator[Path]:
    """One call's temporary directory; the SDK creates it on first use."""
    path = Path(gettempdir()) / f"aichiver-package-call-{uuid4().hex}"
    try:
        yield path
    finally:
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            pass


def _capture_request(invocation: Invocation) -> FetchRequest | None:
    if invocation.entry != "router":
        return None
    if invocation.function_name == "process_url":
        request = invocation.kwargs.get("request")
        return request if type(request) is ProcessUrlRequest else None
    return None


def _matches_request(response: FetchedResponse, request: FetchRequest) -> bool:
    return (canonical_wire_url(response.requested_url) == canonical_wire_url(request.url)
            and response.request_method == request.method
            and (response.request_body or b"") == request.body)


def _same_request(left: FetchRequest, right: FetchRequest) -> bool:
    return (canonical_wire_url(left.url), left.method, left.body, left.content_type) == (
        canonical_wire_url(right.url), right.method, right.body, right.content_type,
    )


def _attempt_key(response: FetchedResponse | None):
    if response is None:
        return None
    return (canonical_wire_url(response.requested_url), response.request_method,
            response.request_body, response.request_content_type, response.finished_at, response.elapsed_ns)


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
