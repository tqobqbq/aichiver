from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse, ProcessUrlResult

from aichiver.site_ai.runtime.context.controls import PeriodicMutationOverlay
from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
)
from aichiver.site_ai.runtime.settlement.activation import (
    settle_activation_prepare as apply_activation_prepare,
)
from aichiver.site_ai.runtime.settlement.frontend import load_render
from aichiver.site_ai.runtime.settlement.models import (
    PeriodicBinding,
    ProcessUrlBinding,
    RenderBinding,
)
from aichiver.site_ai.runtime.settlement.periodic import (
    load_periodic,
    record_periodic_failure,
    settle_periodic,
)
from aichiver.site_ai.runtime.settlement.process_url import (
    load_process_url,
    record_process_url_failure,
    settle_process_url,
    validate_fetch_observation,
)
from aichiver.site_ai.runtime.settlement.transactions import require_session


class SettlementDriver(Protocol):
    """Operation-specific database facts surrounding package execution."""

    def load_process_url(self, operation: ProcessUrlOperation) -> ProcessUrlBinding: ...

    def settle_process_url(
        self,
        operation: ProcessUrlOperation,
        result: ProcessUrlResult,
    ) -> None: ...

    def record_process_url_failure(
        self,
        operation: ProcessUrlOperation,
        failure: BaseException,
    ) -> None: ...

    def settle_activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> None: ...

    def load_render(self, operation: RenderOperation) -> RenderBinding: ...

    def load_periodic(self, operation: PeriodicOperation) -> PeriodicBinding | None: ...

    def settle_periodic(self, operation: PeriodicOperation) -> None: ...

    def record_periodic_failure(
        self,
        operation: PeriodicOperation,
        failure: BaseException,
    ) -> None: ...


class PostgresSettlementDriver:
    """Operation-local facade over the settlement owners.

    Every normal operation uses ``session`` through dispatch commit or rollback.
    Failure methods open an independent transaction only after dispatch has
    confirmed root rollback.
    """

    def __init__(
        self,
        session: Session,
        *,
        urls: DirectUrls,
        session_factory: Callable[[], Session],
        activation_settler: (
            Callable[[Session, ActivationPrepareOperation], None] | None
        ) = None,
        periodic_overlay: Callable[[], PeriodicMutationOverlay | None] | None = None,
    ) -> None:
        self._session = require_session(session)
        if not isinstance(urls, DirectUrls):
            raise TypeError("PostgreSQL settlement requires DirectUrls")
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        if activation_settler is not None and not callable(activation_settler):
            raise TypeError("activation_settler must be callable or None")
        if periodic_overlay is not None and not callable(periodic_overlay):
            raise TypeError("periodic_overlay must be callable or None")
        self._urls = urls
        self._session_factory = session_factory
        self._activation_settler = activation_settler
        self._periodic_overlay = periodic_overlay
        self._process_binding: ProcessUrlBinding | None = None
        self._fetch_observation: FetchedResponse | None = None

    def stage_fetch_observation(self, response: FetchedResponse) -> None:
        self._fetch_observation = validate_fetch_observation(
            self._process_binding,
            response,
        )

    def load_process_url(self, operation: ProcessUrlOperation) -> ProcessUrlBinding:
        binding = load_process_url(self._session, operation)
        self._process_binding = binding
        return binding

    def settle_process_url(
        self,
        operation: ProcessUrlOperation,
        result: ProcessUrlResult,
    ) -> None:
        settle_process_url(
            self._session,
            self._urls,
            operation,
            result,
            self._fetch_observation,
        )

    def record_process_url_failure(
        self,
        operation: ProcessUrlOperation,
        failure: BaseException,
    ) -> None:
        record_process_url_failure(self._session_factory, operation, failure)

    def load_render(self, operation: RenderOperation) -> RenderBinding:
        return load_render(self._session, operation)

    def settle_activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> None:
        apply_activation_prepare(
            self._session,
            self._activation_settler,
            operation,
        )

    def load_periodic(self, operation: PeriodicOperation) -> PeriodicBinding | None:
        return load_periodic(self._session, operation)

    def settle_periodic(self, operation: PeriodicOperation) -> None:
        settle_periodic(self._session, self._periodic_overlay, operation)

    def record_periodic_failure(
        self,
        operation: PeriodicOperation,
        failure: BaseException,
    ) -> None:
        record_periodic_failure(self._session_factory, operation, failure)


__all__ = ["PostgresSettlementDriver", "SettlementDriver"]
