"""Claim acquisition, lock ordering, and lease heartbeat ownership."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Lock, Thread, current_thread
from typing import Any

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.workflow.runner.models import WorkflowRunnerError
from aichiver.site_ai.workflow.state import (
    OP_SELECT,
    STATE_PUBLISHING,
    ClaimLease,
    ClaimToken,
    WorkflowConflict,
    WorkflowNotFound,
)


class _ClaimHeartbeat:
    """Renew one claim while an injected LLM or lifecycle hook is blocking."""

    def __init__(
        self,
        *,
        token: ClaimToken,
        interval_seconds: float,
        renew: Callable[[], Any],
    ) -> None:
        self.token = token
        self.interval_seconds = interval_seconds
        self._renew = renew
        self._stop = Event()
        self._renew_lock = Lock()
        self._failure_lock = Lock()
        self._failure: BaseException | None = None
        self._thread: Thread | None = None
        self._started = False
        self._closed = False

    def __enter__(self) -> _ClaimHeartbeat:
        self.resume()
        return self

    def __exit__(
        self,
        exception_type: object,
        exception: object,
        traceback: object,
    ) -> None:
        self.stop()
        if exception is None:
            self.raise_if_failed()

    def renew_now(self) -> None:
        self.raise_if_failed()
        if self._stop.is_set():
            return
        self._renew_once()
        self.raise_if_failed()

    def raise_if_failed(self) -> None:
        with self._failure_lock:
            failure = self._failure
        if failure is not None:
            raise WorkflowConflict("workflow claim renewal failed") from failure

    def stop(self) -> None:
        self._closed = True
        self.pause()

    def pause(self) -> None:
        self._stop.set()
        thread = self._thread
        if self._started and thread is not None and thread is not current_thread():
            thread.join(timeout=max(1.0, min(self.interval_seconds, 5.0)))
            if thread.is_alive():
                self._record_failure(
                    WorkflowRunnerError("workflow claim renewer did not stop")
                )
        self._thread = None
        self._started = False

    def resume(self) -> None:
        self.raise_if_failed()
        if self._closed or self._started:
            return
        self._stop = Event()
        self._thread = Thread(
            target=self._run,
            name=f"site-ai-claim-{self.token.job_id}-{self.token.epoch}",
            daemon=True,
        )
        self._thread.start()
        self._started = True

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self._renew_once()
            if self._stop.is_set():
                return

    def _renew_once(self) -> None:
        with self._renew_lock:
            if self._stop.is_set():
                return
            try:
                self._renew()
            except BaseException as exc:
                self._record_failure(exc)
                self._stop.set()

    def _record_failure(self, failure: BaseException) -> None:
        with self._failure_lock:
            if self._failure is None:
                self._failure = failure


class _ClaimOperations:
    @contextmanager
    def _target_claim(
        self,
        job_id: int,
        *,
        states: tuple[str, ...],
    ) -> Iterator[tuple[ClaimLease, _ClaimHeartbeat, Any]]:
        """Acquire the package asset lease before advancing the claim epoch."""

        observed = self._read(lambda store: store.get_job(job_id))
        package_id = observed.target_package_id
        if package_id is None:
            raise WorkflowRunnerError("package-scoped workflow has no target")
        with package_asset_lock(self.repository.layout, package_id) as asset_lease:
            with self._claim_under_asset(
                job_id,
                package_id=package_id,
                states=states,
            ) as (lease, heartbeat):
                yield lease, heartbeat, asset_lease

    @contextmanager
    def _claim_under_asset(
        self,
        job_id: int,
        *,
        package_id: int,
        states: tuple[str, ...],
        allow_unselected: bool = False,
    ) -> Iterator[tuple[ClaimLease, _ClaimHeartbeat]]:
        lease = self._take_claim(job_id, states=states)
        target_matches = lease.job.target_package_id == package_id
        selection_matches = (
            allow_unselected
            and lease.job.operation == OP_SELECT
            and lease.job.target_package_id is None
        )
        if not target_matches and not selection_matches:
            self._release_claim_if_current(lease.token)
            raise WorkflowConflict("workflow target changed while awaiting asset lock")
        with self._claim_heartbeat(lease.token) as heartbeat:
            yield lease, heartbeat

    def _take_claim(self, job_id: int, *, states: tuple[str, ...]) -> ClaimLease:
        now = self.clock()
        if STATE_PUBLISHING in states:
            resumed = self._write(
                lambda store: store.resume_publishing_claim(
                    job_id,
                    now=now,
                    expires_at=now + self.claim_ttl,
                )
            )
            if resumed is not None:
                return resumed
        return self._write(
            lambda store: store.take_claim(
                job_id,
                owner=self.owner,
                now=now,
                expires_at=now + self.claim_ttl,
                states=states,
            )
        )

    @contextmanager
    def _claim_heartbeat(self, token: ClaimToken) -> Iterator[_ClaimHeartbeat]:
        heartbeat = _ClaimHeartbeat(
            token=token,
            interval_seconds=self.claim_renew_interval.total_seconds(),
            renew=lambda: self._write(
                lambda store: store.renew_claim(
                    token,
                    expires_at=self.clock() + self.claim_ttl,
                )
            ),
        )
        with heartbeat:
            yield heartbeat

    def _release_claim_if_current(self, token: ClaimToken) -> None:
        try:
            self._write(lambda store: store.release_claim(token))
        except (WorkflowConflict, WorkflowNotFound):
            pass
