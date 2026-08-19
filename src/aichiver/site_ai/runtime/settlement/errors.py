from __future__ import annotations


class OperationSettlementError(RuntimeError):
    pass


class OperationSelectionConflict(OperationSettlementError):
    """The authoritative row no longer matches the frozen selection."""


class TransactionOutcomeUnknown(OperationSettlementError):
    """The root transaction outcome cannot be inferred from this process."""

    def __init__(self, operation: str, message: str) -> None:
        self.operation = operation
        super().__init__(message)


class ProcessUrlCommitOutcomeUnknown(TransactionOutcomeUnknown):
    def __init__(self) -> None:
        super().__init__(
            "process_url",
            "process_url COMMIT outcome is unknown; read back the URL baseline",
        )


class PeriodicCommitOutcomeUnknown(TransactionOutcomeUnknown):
    def __init__(self) -> None:
        super().__init__(
            "periodic",
            "periodic COMMIT outcome is unknown; read back the plan token/version",
        )


class ActivationCommitOutcomeUnknown(TransactionOutcomeUnknown):
    def __init__(self) -> None:
        super().__init__(
            "activation_prepare",
            "activation COMMIT outcome is unknown; use the frozen activation matrix",
        )


class FrontendActionOutcomeIndeterminate(TransactionOutcomeUnknown):
    def __init__(self) -> None:
        super().__init__(
            "frontend_action",
            "frontend action outcome is indeterminate and must not be retried automatically",
        )


class RollbackOutcomeUnknown(TransactionOutcomeUnknown):
    def __init__(self, operation: str) -> None:
        super().__init__(
            operation,
            f"{operation} root transaction rollback could not be confirmed",
        )


class FailureSettlementError(OperationSettlementError):
    def __init__(self, operation: str) -> None:
        self.operation = operation
        super().__init__(f"{operation} failure fact could not be settled")
