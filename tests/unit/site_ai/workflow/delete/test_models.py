from __future__ import annotations

import pytest

from aichiver.site_ai.workflow.delete.models import (
    ApexReplacement,
    DeleteTicket,
    decode_replacement_intent,
    encode_replacement_intent,
)
from aichiver.site_ai.workflow.state import WorkflowInvariantError


@pytest.mark.parametrize("job_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_delete_ticket_accepts_full_signed_job_identity_range(job_id: int) -> None:
    assert DeleteTicket(job_id=job_id, package_id=-1).job_id == job_id


@pytest.mark.parametrize("job_id", (True, 0.0, "0", -(1 << 31) - 1, 1 << 31))
def test_delete_ticket_rejects_non_database_job_identity(job_id: object) -> None:
    with pytest.raises(WorkflowInvariantError, match="delete job id"):
        DeleteTicket(job_id=job_id, package_id=-1)  # type: ignore[arg-type]


@pytest.mark.parametrize("apex_id", (-(1 << 31), -1, 0, 1, (1 << 31) - 1))
def test_delete_replacement_accepts_full_signed_apex_database_integer(
    apex_id: int,
) -> None:
    encoded = encode_replacement_intent({apex_id: 0}, target_package_id=1)

    assert decode_replacement_intent(encoded, target_package_id=1) == {apex_id: 0}
    assert ApexReplacement(apex_domain_id=apex_id, package_id=0).apex_domain_id == apex_id


@pytest.mark.parametrize("apex_id", (True, "1", 1.0, -(1 << 31) - 1, 1 << 31))
def test_delete_replacement_rejects_invalid_apex_ids(apex_id: object) -> None:
    with pytest.raises(WorkflowInvariantError, match="replacement apex id"):
        encode_replacement_intent({apex_id: 0}, target_package_id=1)  # type: ignore[arg-type]
    with pytest.raises(WorkflowInvariantError, match="replacement apex id"):
        ApexReplacement(apex_domain_id=apex_id, package_id=0)  # type: ignore[arg-type]
