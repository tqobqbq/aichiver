import pytest

from aichiver.site_ai.runtime.protocol.codec import encode_operation_result
from aichiver.site_ai.runtime.protocol.results import ValidationRolledBack
from aichiver.site_ai.workflow.runner.models import (
    ActivationRuntime,
    TargetDecision,
    TargetKind,
    ValidationRuntime,
)

from tests.unit.site_ai.workflow.runner.support import _Worker, _backend_terminated


def test_target_decision_uses_full_nonzero_signed_package_identity() -> None:
    assert TargetDecision(TargetKind.EXISTING, -17).package_id == -17
    assert TargetDecision(TargetKind.EXISTING, 17).package_id == 17
    with pytest.raises(Exception, match="nonzero signed"):
        TargetDecision(TargetKind.EXISTING, 0)
    with pytest.raises(Exception, match="only an existing"):
        TargetDecision(TargetKind.CREATE, 3)


def test_lifecycle_runtimes_require_one_worker_launcher() -> None:
    worker = _Worker(encode_operation_result(ValidationRolledBack()))
    validation = ValidationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )
    activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )
    assert validation.operation_executor is activation.operation_executor

    with pytest.raises(TypeError, match="execute"):
        ValidationRuntime(
            operation_executor=object(),  # type: ignore[arg-type]
            backend_probe=_backend_terminated,
        )
    with pytest.raises(TypeError, match="execute"):
        ActivationRuntime(
            operation_executor=object(),  # type: ignore[arg-type]
            backend_probe=_backend_terminated,
        )

    with pytest.raises(TypeError, match="backend_probe"):
        ValidationRuntime(
            operation_executor=worker,
            backend_probe=object(),  # type: ignore[arg-type]
        )
