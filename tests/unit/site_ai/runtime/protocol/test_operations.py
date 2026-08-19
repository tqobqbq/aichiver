from __future__ import annotations

from uuid import UUID

import pytest

from site_package_sdk import CaptureRef, FrontendActionRequest

from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
    ValidationOperation,
    operation_kind,
)


def _operations() -> tuple[object, ...]:
    return (
        ProcessUrlOperation(FrontierSelection(7, 101, None, None)),
        RenderOperation("https://example.com/path", CaptureRef("get", 9)),
        ValidationOperation("job-1", -7, "1" * 64),
        ActivationPrepareOperation(
            "job-2",
            12,
            "worker-1",
            3,
            0,
            "2" * 40,
            "3" * 64,
            "4" * 40,
        ),
        PeriodicOperation(
            PeriodicSelection(
                8,
                4,
                True,
                99,
                12,
                "refresh",
                60,
                None,
                None,
                0,
                UUID("abcdefab-cdef-4abc-9234-abcdefabcdef"),
            )
        ),
        FrontendActionOperation(
            12,
            "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg",
            "5" * 40,
            "6" * 64,
            "console",
            "frontend/dist",
            "7" * 64,
            FrontendActionRequest("refresh", {"limit": 3}),
        ),
    )


def test_operation_kind_is_exhaustive_for_owned_request_types() -> None:
    assert tuple(operation_kind(item) for item in _operations()) == tuple(OperationKind)


def test_operation_envelope_exposes_kind_and_validates_trace_id() -> None:
    operation = _operations()[0]
    envelope = OperationEnvelope(operation, trace_id="trace-1")  # type: ignore[arg-type]

    assert envelope.request is operation
    assert envelope.operation is OperationKind.PROCESS_URL
    with pytest.raises(ValueError, match="encoded length"):
        OperationEnvelope(operation, trace_id="")  # type: ignore[arg-type]


def test_operation_envelope_rejects_unknown_request_type() -> None:
    with pytest.raises(TypeError, match="unsupported operation type"):
        OperationEnvelope(object())  # type: ignore[arg-type]


def test_frontend_operation_rejects_noncanonical_static_root() -> None:
    values = _operations()[-1]
    assert isinstance(values, FrontendActionOperation)
    with pytest.raises(ValueError, match="canonical relative POSIX"):
        FrontendActionOperation(
            values.package_id,
            values.package_revision,
            values.source_commit_oid,
            values.source_digest,
            values.registered_name,
            "frontend/../dist",
            values.materialized_digest,
            values.request,
        )
