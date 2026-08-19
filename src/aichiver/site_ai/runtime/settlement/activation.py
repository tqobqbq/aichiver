"""Activation-prepare settlement against the operation root transaction."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from aichiver.site_ai.runtime.protocol.operations import ActivationPrepareOperation
from aichiver.site_ai.runtime.settlement.errors import OperationSettlementError


def settle_activation_prepare(
    session: Session,
    callback: Callable[[Session, ActivationPrepareOperation], None] | None,
    operation: ActivationPrepareOperation,
) -> None:
    if type(operation) is not ActivationPrepareOperation:
        raise TypeError("operation must be ActivationPrepareOperation")
    if callback is None:
        raise OperationSettlementError(
            "activation settlement is not configured for this worker"
        )
    callback(session, operation)


__all__ = ["settle_activation_prepare"]
