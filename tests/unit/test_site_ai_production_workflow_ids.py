from __future__ import annotations

import pytest

from webarchiver.db.enums import LlmOperation, LlmState
from webarchiver.site_ai import production_workflow
from webarchiver.site_ai.workflow_state import WorkflowInvariantError


@pytest.mark.parametrize(
    "apex_domain_id",
    (-(1 << 31), -1, 0, (1 << 31) - 1),
)
def test_production_workflow_accepts_every_postgresql_integer_apex_identity(
    apex_domain_id: int,
) -> None:
    snapshot = production_workflow._job_snapshot(
        (
            1,
            apex_domain_id,
            2,
            LlmOperation.CREATE.code,
            LlmState.VALIDATING.code,
            None,
            "a" * 64,
            None,
            1,
            None,
        )
    )

    assert snapshot.apex_domain_id == apex_domain_id


@pytest.mark.parametrize("value", (True, 0.0, "0", -(1 << 31) - 1, 1 << 31))
def test_production_workflow_rejects_invalid_apex_identity(value: object) -> None:
    with pytest.raises(WorkflowInvariantError, match="job apex is invalid"):
        production_workflow._apex_domain_id(value, label="job apex")


@pytest.mark.parametrize("value", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_production_workflow_accepts_every_postgresql_integer_job_id(
    value: int,
) -> None:
    assert production_workflow._signed_id(value, label="job id") == value


@pytest.mark.parametrize("value", (-(1 << 31), -1, 1, (1 << 31) - 1))
def test_production_workflow_accepts_every_nonzero_package_id(value: int) -> None:
    assert production_workflow._nonzero_id(value, label="package id") == value


@pytest.mark.parametrize("value", (0, True, 1.0, "1", -(1 << 31) - 1, 1 << 31))
def test_production_workflow_rejects_invalid_nondefault_package_ids(
    value: object,
) -> None:
    with pytest.raises(WorkflowInvariantError, match="package id"):
        production_workflow._nonzero_id(value, label="package id")
