from __future__ import annotations

import pytest

from aichiver.api.routes.site_ai.schemas import (
    DeletePackageRequest,
    PromoteKnowledgeRequest,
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


def _valid_knowledge_promotion() -> dict[str, object]:
    return {
        "apex_domain_id": 1,
        "candidate_commit_oid": "opaque/non-hex-commit",
        "review_epoch": 3,
        "manifest_sha256": "a" * 64,
        "candidate_path": "principles/candidate.md",
        "candidate_sha256": "b" * 64,
        "approved_path": "approved.md",
        "reviewed_content": "reviewed knowledge",
        "expected_approved_sha256": None,
        "reviewed_generic_attestation": True,
    }


@pytest.mark.parametrize("candidate_commit_oid", ["opaque/non-hex-commit", "x" * 128])
def test_knowledge_promotion_accepts_a_normalized_opaque_commit_oid(
    candidate_commit_oid: str,
) -> None:
    payload = _valid_knowledge_promotion()
    payload["candidate_commit_oid"] = candidate_commit_oid
    request = PromoteKnowledgeRequest.model_validate(payload)

    assert request.candidate_commit_oid == candidate_commit_oid


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("candidate_commit_oid", "x" * 129),
        ("candidate_commit_oid", " padded"),
        ("candidate_commit_oid", "opaque\x00commit"),
        ("review_epoch", True),
        ("review_epoch", 1 << 63),
        ("manifest_sha256", "A" * 64),
        ("candidate_sha256", "a" * 63),
        ("reviewed_generic_attestation", False),
        ("reviewed_content", "🙂" * 2049),
    ],
)
def test_knowledge_promotion_rejects_invalid_wire_values(
    field: str,
    value: object,
) -> None:
    payload = _valid_knowledge_promotion()
    payload[field] = value

    with pytest.raises(ValueError):
        PromoteKnowledgeRequest.model_validate(payload)


def test_knowledge_promotion_requires_the_approved_cas_field_and_forbids_extras() -> (
    None
):
    missing = _valid_knowledge_promotion()
    missing.pop("expected_approved_sha256")
    extra = _valid_knowledge_promotion()
    extra["automatic_promotion"] = True

    with pytest.raises(ValueError):
        PromoteKnowledgeRequest.model_validate(missing)
    with pytest.raises(ValueError):
        PromoteKnowledgeRequest.model_validate(extra)
