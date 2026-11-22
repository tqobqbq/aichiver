from __future__ import annotations

import pytest

from aichiver.api.packages.schemas import (
    ReviewRequest,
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


@pytest.mark.parametrize("action,instruction", [
    ("accept", "unexpected instruction"),
    ("reject", "unexpected instruction"),
    ("modify", None),
    ("modify", ""),
    ("modify", " \t\n "),
])
def test_review_shape_rejects_missing_blank_or_unexpected_instruction(action, instruction) -> None:
    with pytest.raises(ValueError):
        ReviewRequest.model_validate({
            "action": action, "instruction": instruction,
            "expected_candidate_commit_oid": "a" * 40, "expected_review_epoch": 1,
        })


@pytest.mark.parametrize("action", ["accept", "modify", "reject"])
def test_review_requires_the_exact_candidate_and_review_epoch(action: str) -> None:
    commit_oid = "a" * 40
    request = ReviewRequest.model_validate(
        {
            "action": action,
            "expected_candidate_commit_oid": commit_oid,
            "expected_review_epoch": 2,
            **({"instruction": "Make the requested changes"} if action == "modify" else {}),
        }
    )
    assert request.expected_candidate_commit_oid == commit_oid
    assert request.expected_review_epoch == 2
    for field in ("expected_candidate_commit_oid", "expected_review_epoch"):
        payload = request.model_dump()
        payload.pop(field)
        with pytest.raises(ValueError):
            ReviewRequest.model_validate(payload)


@pytest.mark.parametrize("epoch", [True, 0, -1, 1.0, "1"])
def test_review_rejects_a_nonpositive_or_nonstrict_epoch(epoch: object) -> None:
    with pytest.raises(ValueError):
        ReviewRequest.model_validate(
            {
                "action": "accept",
                "expected_candidate_commit_oid": "a" * 40,
                "expected_review_epoch": epoch,
            }
        )
