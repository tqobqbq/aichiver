from __future__ import annotations

import pytest

from aichiver.api.packages.schemas import (
    StartJobRequest,
)


@pytest.mark.parametrize(
    "apex_domain_id",
    [-(1 << 31), -1, 0, (1 << 31) - 1],
)
def test_start_job_request_accepts_the_full_signed_int32_apex_range(
    apex_domain_id: int,
) -> None:
    request = StartJobRequest.model_validate(
        {"apex_domain_id": apex_domain_id, "operation": "select"}
    )

    assert request.apex_domain_id == apex_domain_id


@pytest.mark.parametrize(
    "apex_domain_id",
    [-(1 << 31) - 1, 1 << 31, True, 1.0, "1"],
)
def test_start_job_request_rejects_non_signed_int32_apex_values(
    apex_domain_id: object,
) -> None:
    with pytest.raises(ValueError):
        StartJobRequest.model_validate(
            {"apex_domain_id": apex_domain_id, "operation": "select"}
        )


@pytest.mark.parametrize(
    "package_id",
    [-(1 << 31), -1, 0, 1, (1 << 31) - 1],
)
def test_start_job_request_accepts_full_package_range(
    package_id: int,
) -> None:
    request = StartJobRequest.model_validate(
        {
            "apex_domain_id": 1,
            "operation": "repair",
            "target_package_id": package_id,
        }
    )

    assert request.target_package_id == package_id


@pytest.mark.parametrize("payload", [
    {"operation": "select", "target_package_id": 1},
    {"operation": "repair"},
    {"operation": "repair", "target_package_id": None},
])
def test_start_job_shape_rejects_incompatible_operation_and_target(payload) -> None:
    with pytest.raises(ValueError):
        StartJobRequest.model_validate({"apex_domain_id": 1, **payload})
