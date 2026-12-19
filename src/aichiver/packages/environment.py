"""A package call's durable SDK stages borrowing the application's shared resources."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from copy import copy
import logging
from pathlib import Path
import shutil
import time
from tempfile import gettempdir
from uuid import uuid4
from threading import Lock
from typing import TYPE_CHECKING

from sqlalchemy import update
from sqlalchemy.orm import Session

from site_package_sdk import FetchRequest, FetchedResponse, ProcessUrlRequest, ProcessUrlResult
from site_package_sdk.http import FetchError

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.db.models import GetUrlState
from aichiver.db.enums import GetUrlErrorKind, UrlKind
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
    CONTROL_FAILURES,
    CallObservations,
    FetchFailureObservation,
    FetchObservation,
    Invocation,
    PackageContractError,
    PackageSettlementFailed,
)
from aichiver.packages.failure_receipts import FailureReceipt, persist_failure_receipts
from aichiver.packages.failures import exception_error_kind
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.stages import OperationStages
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
        learning: object | None = None,
        reserve_http: Callable[[str, float | None], float | None] | None = None,
        rate_limit_windows: tuple[tuple[int, int], ...] | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.runtime = runtime
        self.session_factory = session_factory
        self.layout = layout
        self.http = http
        self.browser = browser
        self.storage = storage
        self.learning_runtime = learning
        self.reserve_http = reserve_http
        self.rate_limit_windows = rate_limit_windows
        self._outcome = "completed"
        # The running call's driver connection; the supervisor thread may cancel it.
        self._connection_lock = Lock()
        self._connection = None
        self._children = []
        self._children_lock = Lock()
        self._parent = None

    def fork(self):
        child = copy(self)
        child._connection_lock = Lock()
        child._connection = None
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
            if child_observations.committed_fetch_observation is not None:
                observations.committed_fetch_observation = child_observations.committed_fetch_observation

    def after_call(self, result: object) -> object:
        if type(result) is ProcessUrlResult:
            response = self._last_response or result.page
            if response is not None:
                self._observations.http_status = response.status_code
            if result.outcome != "failed" and self._observations.request_error is not None:
                from dataclasses import replace
                result = replace(ProcessUrlResult.failed(self._observations.request_error), captures=result.captures)
            elif result.outcome != "failed" and response is not None and not 200 <= response.status_code < 300:
                # Retained bytes remain useful evidence; HTTP errors are not script exceptions.
                from dataclasses import replace
                result = replace(ProcessUrlResult.failed("http_error", reason_code=f"http_{response.status_code}"),
                                 captures=result.captures)
            if result.page is not None:
                from aichiver.crawl.analysis import process_page

                result, self._page_observation = process_page(
                    self._active_context, result, observe=self._observe_host_phase,
                )
            self._outcome = result.outcome
        return result

    @contextmanager
    def _observe_host_phase(self, name: str):
        cancellation = self._active_context.cancellation
        wall, cpu = time.monotonic(), time.thread_time()
        remaining = cancellation.remaining_seconds()
        try:
            yield
        finally:
            self._observations.host_phases[name] = {
                "wall_seconds": time.monotonic() - wall,
                "cpu_seconds": time.thread_time() - cpu,
                "remaining_before": remaining,
                "remaining_after": cancellation.remaining_seconds(),
            }

    @contextmanager
    def operation(
        self,
        invocation: Invocation,
        cancellation: RunCancellation,
        admit: Callable[[list[str]], list[bool]],
        observations: CallObservations,
        *,
        before_commit: Callable[[Session], None] | None = None,
    ) -> Iterator[DirectOperationContext]:
        learning = OperationLearning(self.learning_runtime, cancellation.deadline)
        self._observations = observations
        self._children = []
        self._outcome = "completed"
        self._page_observation = None
        self._response_kind = None
        # Keep only root attempt identities after settlement, not child bodies.
        self._root_failed_attempts = self._parent._root_failed_attempts if self._parent is not None else set()
        self._pending_receipts: list[FailureReceipt] = []
        self._stored_attempts = self._parent._stored_attempts if self._parent is not None else {}
        self._last_response: FetchedResponse | None = None
        self._last_failure_elapsed_ns: int = 0
        capture_request = _capture_request(invocation)
        source = capture_request if capture_request is not None and capture_request.method == "GET" else None
        atomic = invocation.entry in {"lifecycle", "admission"}
        records_failures = not atomic
        def reserve(url: str) -> float | None:
            # Politeness cannot be bypassed by composing a runtime without a throttle.
            if self.reserve_http is None:
                raise PackageContractError("HTTP quota backend is unavailable")
            return self.reserve_http(url, cancellation.deadline)

        def received(response: FetchedResponse) -> None:
            # Retain POST and custom-pipeline bytes too, before parsing can fail.
            if capture_request is not None and _matches_request(response, capture_request):
                observations.http_status = response.status_code
                observations.request_error = None
                self._last_response = response
                self._last_failure_elapsed_ns = 0
                if self._parent is not None:
                    self._parent._last_response = response
                    self._parent._last_failure_elapsed_ns = 0
                    self._parent._observations.http_status = response.status_code
                    self._parent._observations.request_error = None

        def request_failed(fetch: FetchRequest, failure: BaseException) -> None:
            elapsed = max(0, int(getattr(failure, "elapsed_ns", 0) or 0))
            if capture_request is not None and _same_request(fetch, capture_request):
                observations.request_error = exception_error_kind(failure)
                self._last_failure_elapsed_ns = elapsed
                if self._parent is not None:
                    self._parent._observations.request_error = observations.request_error
                    self._parent._last_failure_elapsed_ns = elapsed

        def response_type(response: FetchedResponse) -> bool:
            if source is None or not _matches_request(response, source):
                return True
            context = self._active_context
            allowed = context.stages.call("urls.observe_response_type", lambda: self._urls.observe_response_type(response))
            self._response_kind = response.url_kind
            if self._parent is not None:
                self._parent._response_kind = response.url_kind
            return allowed

        with (
            self.http.operation(
                cancellation, reserve_request=reserve, on_response=received, on_response_type=response_type,
                on_failure=request_failed,
                # Scheduled work yields its worker and Cell while quota is unavailable.
                wait_for_quota=not (invocation.entry == "periodic" or (
                    invocation.entry == "router" and invocation.function_name == "process_url"
                )),
            ),
            self.browser.operation(cancellation),
            self.session_factory() as session,
            (nullcontext(self._parent._active_context.scratch) if self._parent is not None else
             _scratch_path()) as scratch,
        ):
            try:
                context, urls, source_url_id = self._context(
                    session, invocation, scratch, cancellation, admit, learning, observations,
                    capture_request, source,
                )
                self._active_context = context
                self._urls = urls
                def connect():
                    connection = session.connection().connection.driver_connection
                    with self._connection_lock:
                        self._connection = connection
                    cancellation.raise_if_cancelled()

                def committed():
                    observations.committed_fetch_observation = self._fetch_observation
                    if records_failures:
                        self._persist_failures(capture_request, observations)

                def rolled_back():
                    self._fetch_observation = observations.committed_fetch_observation
                    self._source_capture_id = None
                    urls.discard_pending_feedback()

                context.stages = OperationStages(
                    session, cancellation,
                    atomic=atomic,
                    connect=connect, settle=self._settle,
                    committed=committed, rolled_back=rolled_back,
                )
                yield context
                # The Cell has transferred the return value before leaving this scope.
                cancellation.raise_if_cancelled()
                context.stages.check_finished()
                if invocation.commit:
                    if before_commit is not None:
                        before_commit(session)
                    with cancellation.commit_scope():
                        if session.in_transaction():
                            self._settle(session.commit)
                    observations.committed_fetch_observation = self._fetch_observation
                else:
                    self._settle(session.rollback)
            except BaseException as failure:
                if observations.package_returned:
                    observations.host_failure = True
                self._settle(session.rollback)
                if (records_failures and capture_request is not None
                        and _attempt_key(self._last_response) not in self._root_failed_attempts
                        and isinstance(failure, Exception) and not isinstance(
                    failure, (*CONTROL_FAILURES, RateLimitDeferred),
                )):
                    response = self._last_response
                    if response is not None and not _matches_request(response, capture_request):
                        response = None
                    elapsed_ns = max(0, int(getattr(failure, "elapsed_ns", 0) or self._last_failure_elapsed_ns))
                    self._stage_receipt(
                        capture_request, exception_error_kind(failure), str(failure), response,
                        count_apex_failure=not observations.host_failure,
                        elapsed_ns=elapsed_ns,
                    )
                raise
            finally:
                if records_failures:
                    self._persist_failures(capture_request, observations)
                if self._parent is None:
                    self._root_failed_attempts.clear()
                    self._stored_attempts.clear()
                self._pending_receipts.clear()
                self._last_response = None
                self._last_failure_elapsed_ns = 0
            if invocation.commit and self._parent is None:
                self._publish_discovery(urls, source_url_id)

    def _stage_receipt(self, request, kind, message, response, *, count_apex_failure=True, elapsed_ns: int = 0):
        receipt = FailureReceipt(
            request, kind, message, response, datetime.now(UTC),
            capture=self._stored_attempts.pop(_attempt_key(response), None),
            count_apex_failure=count_apex_failure,
            elapsed_ns=elapsed_ns if response is None else response.elapsed_ns,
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
        capture_request: ProcessUrlRequest | None,
        source: ProcessUrlRequest | None,
    ) -> tuple[DirectOperationContext, DirectUrls, int | None]:
        package_id = self.snapshot.package_id
        source_url_id = None if source is None else source.url_id
        self._fetch_observation: FetchObservation | None = None
        self._source_capture_id: int | None = None

        def archive_stored(response, result) -> None:
            if result.created:
                self._stored_attempts[_attempt_key(response)] = result.capture
            if capture_request is not None and _matches_request(response, capture_request):
                self._last_response = response
            if source is not None and response.request_method == "GET" and canonical_wire_url(response.requested_url) == source.url:
                self._source_capture_id = result.capture.id

        def fetch_observation(response: FetchedResponse) -> None:
            self._last_response = response
            if source is None:
                return
            if response.request_method != "GET" or canonical_wire_url(response.requested_url) != source.url:
                raise ValueError("fetch observation belongs to another request")
            now = datetime.now(UTC).replace(microsecond=0)
            observations.fetch_failure = None
            error = None
            if response.challenge_provider:
                error = GetUrlErrorKind.PERMISSION_DENIED
            elif not 200 <= response.status_code < 300:
                error = GetUrlErrorKind.HTTP_ERROR
            success_at = session.scalar(
                update(GetUrlState).where(GetUrlState.url_id == source.url_id).values(
                    last_fetch_attempted_at=now,
                    last_fetch_success_at=now if error is None else GetUrlState.last_fetch_success_at,
                    last_http_status=response.status_code, last_fetch_error_kind=error,
                ).returning(GetUrlState.last_fetch_success_at)
            )
            self._fetch_observation = FetchObservation(source.url_id, now, response.status_code, success_at, error)

        def fetch_failure(requested_url: str, failure: BaseException) -> None:
            self._last_response = failure.partial_response if isinstance(failure, FetchError) else None
            if source is None:
                return
            if canonical_wire_url(requested_url) != source.url:
                raise ValueError("fetch failure belongs to another request")
            observations.fetch_failure = FetchFailureObservation(
                url_id=source.url_id,
                attempted_at=datetime.now(UTC).replace(microsecond=0),
                error_kind=exception_error_kind(failure),
            )

        def stage_failure(
            fetch: FetchRequest, *, error_kind: str, error_message: str | None = None,
            response: FetchedResponse | None = None,
        ) -> None:
            if invocation.entry == "admission":
                raise PackageContractError("admission does not support acquisition failure receipts")
            try:
                kind = GetUrlErrorKind(error_kind)
            except ValueError:
                choices = ", ".join(kind.value for kind in GetUrlErrorKind)
                raise ValueError(
                    f"archive.stage_failure error_kind must be one of {choices}; got {error_kind!r}"
                ) from None
            if response is not None and (
                canonical_wire_url(fetch.url) != canonical_wire_url(response.requested_url)
                or fetch.method != response.request_method
            ):
                raise ValueError("failure response belongs to another request")
            if capture_request is not None and _same_request(fetch, capture_request):
                self._last_response = response
                self._root_failed_attempts.add(_attempt_key(response))
            self._stage_receipt(
                fetch, kind, error_message, response,
                elapsed_ns=self._last_failure_elapsed_ns if response is None else response.elapsed_ns,
            )
            if (source is not None and fetch.method == "GET"
                    and canonical_wire_url(fetch.url) == source.url
                    and kind in {GetUrlErrorKind.NETWORK_ERROR, GetUrlErrorKind.TIMEOUT}):
                observations.fetch_failure = FetchFailureObservation(
                    source.url_id, datetime.now(UTC).replace(microsecond=0), kind,
                )

        admission = PackageAdmission(
            package_id, admit_local=admit,
            admit_foreign=foreign_admission(self.runtime, cancellation.deadline),
        )
        urls = DirectUrls(
            session, packages=admission, learning=learning, current_url_id=source_url_id,
        )
        context = DirectOperationContext(
            db=DatabaseSession(session),
            auth=DirectAuth(session),
            http=self.http,
            browser=self.browser,
            archive=DirectArchive(
                session, storage=self.storage,
                on_stored=archive_stored,
                on_failure=stage_failure,
            ),
            learning=learning,
            urls=urls,
            periodic=DirectPeriodicControl(session, package_id),
            packages=DirectPackages(session, admission=admission),
            scratch=scratch,
            resources=self.layout.package_resources(package_id),
            stage_fetch_observation=fetch_observation,
            stage_fetch_failure=fetch_failure,
            cancellation=cancellation,
            rate_limits=DirectRateLimits(session, self.rate_limit_windows),
        )
        return context, urls, source_url_id

    def _publish_discovery(self, urls: DirectUrls, source_url_id: int | None) -> None:
        """After COMMIT: log the page's admission counts and offer the page for labeling."""
        for child in self._children:
            urls.absorb(child._urls)
            if child._source_capture_id is not None:
                self._source_capture_id = child._source_capture_id
            if child._page_observation is not None:
                self._page_observation = child._page_observation
        counts = urls.take_frontier_counts()
        runtime, page = self.learning_runtime, self._page_observation
        if runtime is None:
            return
        try:
            if counts:
                runtime.record_frontier_decisions({
                    "source_url_id": source_url_id,
                    "source_value": None if page is None else page.prediction.value,
                    "source_percentile": None if page is None else page.prediction.percentile,
                    "counts": counts,
                })
            if (page is not None and source_url_id is not None and self._source_capture_id is not None
                    and self._outcome == "completed" and self._response_kind in {None, UrlKind.PAGE}):
                runtime.observe_page(source_url_id, self._source_capture_id, page.extraction, page.prediction)
        except Exception:
            # Learning state is losable. A failed ingress cannot undo COMMIT
            # or turn the already committed package result into a failed call.
            _logger.exception("post-commit learning ingress failed")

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


def _capture_request(invocation: Invocation) -> ProcessUrlRequest | None:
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


__all__ = ["ProductionRunEnvironment"]
