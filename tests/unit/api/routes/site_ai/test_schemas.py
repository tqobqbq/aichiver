from __future__ import annotations

import pytest

from aichiver.api.routes.site_ai.schemas import DeletePackageRequest, StartJobRequest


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
    [-(1 << 31), -1, 1, (1 << 31) - 1],
)
def test_start_job_request_accepts_full_nonzero_package_range(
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


@pytest.mark.parametrize(
    "apex_domain_id",
    [-(1 << 31), -1, 0, (1 << 31) - 1],
)
def test_delete_replacement_map_accepts_the_full_signed_int32_apex_range(
    apex_domain_id: int,
) -> None:
    request = DeletePackageRequest.model_validate(
        {"replacements": {str(apex_domain_id): 0}}
    )

    assert request.replacements == {apex_domain_id: 0}


@pytest.mark.parametrize(
    "package_id",
    [-(1 << 31), -1, 0, (1 << 31) - 1],
)
def test_delete_replacement_map_accepts_the_full_signed_package_range(
    package_id: int,
) -> None:
    request = DeletePackageRequest.model_validate({"replacements": {"1": package_id}})

    assert request.replacements == {1: package_id}


@pytest.mark.parametrize(
    "apex_domain_id",
    [
        -(1 << 31) - 1,
        1 << 31,
        True,
        1.0,
        str(-(1 << 31) - 1),
        str(1 << 31),
        "01",
        "+1",
        "-0",
        "true",
    ],
)
def test_delete_replacement_map_rejects_non_signed_int32_apex_values(
    apex_domain_id: object,
) -> None:
    with pytest.raises(ValueError):
        DeletePackageRequest.model_validate({"replacements": {apex_domain_id: 0}})
