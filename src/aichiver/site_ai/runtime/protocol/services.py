from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeAlias

from sqlalchemy.orm import Session

from aichiver.site_ai.runtime.context.factory import DirectContextFactory
from aichiver.site_ai.runtime.limits import DEFAULT_RENDER_RESULT_MAX_BYTES
from aichiver.site_ai.runtime.protocol.operations import OperationEnvelope
from aichiver.site_ai.runtime.package_registry import PackageRegistry
from aichiver.site_ai.runtime.settlement.driver import SettlementDriver
from aichiver.site_ai.runtime.validation import ExactSnapshotResolver


@dataclass(slots=True)
class OperationServices:
    """All operation-local objects owned by one disposable worker."""

    session: Session
    registry: PackageRegistry
    contexts: DirectContextFactory
    settlements: SettlementDriver
    snapshots: ExactSnapshotResolver
    render_result_max_bytes: int = DEFAULT_RENDER_RESULT_MAX_BYTES
    frontend_json_max_bytes: int = 1 * 1024 * 1024
    close_resources: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.session, Session):
            raise TypeError("operation services require a SQLAlchemy Session")
        if type(self.registry) is not PackageRegistry:
            raise TypeError("registry must be PackageRegistry")
        if type(self.contexts) is not DirectContextFactory:
            raise TypeError("contexts must be DirectContextFactory")
        if self.contexts.dependencies.session is not self.session:
            raise ValueError("direct contexts must use the operation root session")
        self.render_result_max_bytes = _positive_limit(
            self.render_result_max_bytes,
            "render_result_max_bytes",
        )
        self.frontend_json_max_bytes = _positive_limit(
            self.frontend_json_max_bytes,
            "frontend_json_max_bytes",
        )
        if self.close_resources is not None and not callable(self.close_resources):
            raise TypeError("close_resources must be callable or None")

    def close(self) -> None:
        failure: BaseException | None = None
        try:
            self.session.close()
        except BaseException as exc:
            failure = exc
        if self.close_resources is not None:
            try:
                self.close_resources()
            except BaseException as exc:
                if failure is None:
                    failure = exc
                else:
                    failure.add_note(f"resource cleanup also failed: {exc}")
        if failure is not None:
            raise failure


ServicesFactory: TypeAlias = Callable[[OperationEnvelope], OperationServices]


def _positive_limit(value: object, label: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if value <= 0:
        raise ValueError(f"{label} must be positive")
    return value


__all__ = ["OperationServices", "ServicesFactory"]
