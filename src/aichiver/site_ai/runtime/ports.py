"""Narrow host-side ports for dispatch and recovery observation."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session
from site_package_sdk import ProcessUrlResult

from aichiver.site_ai.extensions.discovery_feedback import (
    DiscoveryFeedbackSummary,
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackDispatch,
    FastFeedbackReleaseReason,
    LanePushResult,
)
from aichiver.page_reward import PageRewardObservation
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    LearningPredictionHandler,
)

from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    ValidationOperation,
)


class OperationExecutor(Protocol):
    """Execute one strict operation envelope outside the application layer."""

    def execute(self, envelope: Mapping[str, object]) -> object: ...


@runtime_checkable
class ProcessResultEnvelope(Protocol):
    """Neutral receipt for one process worker's post-transaction result.

    The application layer can unwrap the public operation result and forward
    bounded coordinator facts without depending on the private wire codec.
    Implementations are produced only after the worker has established the
    root transaction outcome.
    """

    @property
    def public_result(self) -> Mapping[str, object]: ...

    @property
    def known_commit(self) -> bool: ...

    @property
    def discoveries(self) -> tuple[SelectedDiscoveryFeedback, ...]: ...

    @property
    def summaries(self) -> tuple[DiscoveryFeedbackSummary, ...]: ...

    @property
    def summaries_complete(self) -> bool: ...

    @property
    def page_reward_observation(self) -> PageRewardObservation | None: ...


class FastFeedbackCoordinator(Protocol):
    """Coordinator-only scheduling and known-COMMIT learning surface."""

    def reserve_fast(
        self,
        *,
        ordinary_backlog: bool,
        occupied_url_ids: Collection[int] = (),
    ) -> FastFeedbackDispatch | None: ...

    def contains_fast_url(self, url_id: int) -> bool: ...

    def permit_fast_retry(
        self,
        url_id: int,
        *,
        ordinary_backlog: bool,
    ) -> bool:
        """Return a burst permit without transferring the existing owner."""

        ...

    def note_ordinary_dispatch(self) -> None: ...

    def settle_process_result(
        self,
        *,
        url_id: int,
        result: ProcessUrlResult,
        known_commit: bool,
        page_observation: PageRewardObservation | None,
        discoveries: tuple[SelectedDiscoveryFeedback, ...],
        summaries: tuple[DiscoveryFeedbackSummary, ...],
        summaries_complete: bool,
        occupied_url_ids: Collection[int] = (),
    ) -> tuple[LanePushResult, ...]: ...

    def release_fast(
        self,
        url_id: int,
        reason: FastFeedbackReleaseReason,
    ) -> bool:
        """Release an owner, or return False only when absence is confirmed.

        An exception means the release outcome is indeterminate and callers
        must retain their local ownership until a later retry confirms it.
        """

        ...

    def clear_fast(
        self,
        reason: FastFeedbackReleaseReason,
        *,
        reopen: bool = False,
    ) -> int: ...

    @property
    def fast_feedback_live_count(self) -> int: ...


@runtime_checkable
class RemoteOperationFailure(Protocol):
    """Stable failure facts exposed by a remote operation executor."""

    error_kind: str
    worker_message: str


class ProcessUrlRolloverFence(Protocol):
    def __call__(self, session: Session) -> None: ...


class ValidationBackendProbe(Protocol):
    def __call__(
        self,
        session: Session,
        operation: ValidationOperation,
    ) -> bool: ...


class ActivationBackendProbe(Protocol):
    def __call__(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> bool: ...


__all__ = [
    "ActivationBackendProbe",
    "FastFeedbackCoordinator",
    "LearningPredictionHandler",
    "OperationExecutor",
    "ProcessResultEnvelope",
    "ProcessUrlRolloverFence",
    "RemoteOperationFailure",
    "ValidationBackendProbe",
]
