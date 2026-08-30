from __future__ import annotations

import hashlib

import pytest
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, LlmJob
from aichiver.site_ai.authoring.review.proposals import (
    PROPOSAL_PROFILE,
)
from aichiver.site_ai.console.service import SiteAiConsoleService
from aichiver.site_ai.workflow.proposals import KnowledgeProposalRound

REVIEW_EPOCH = 4
CAPTURED_AT = "2026-08-24T12:00:00+00:00"


def test_inspect_and_explicit_promotion_round_trip(api) -> None:
    client, db, console = api
    seeded = _seed_review_proposal(db, console)

    inspected = client.get(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal",
        params=_identity_query(seeded),
    )

    assert inspected.status_code == 200
    assert inspected.json() == {
        "profile": PROPOSAL_PROFILE,
        "job_id": seeded.job_id,
        "apex_domain_id": 1,
        "candidate_commit_oid": seeded.candidate_commit_oid,
        "review_epoch": REVIEW_EPOCH,
        "manifest_sha256": seeded.manifest_sha256,
        "captured_at": CAPTURED_AT,
        "topics": [
            {
                "candidate_path": "principles/candidate.md",
                "candidate_sha256": seeded.candidate_sha256,
                "content": "candidate knowledge\n",
                "suggested_approved_path": "principles/candidate.md",
                "expected_approved_sha256": None,
                "promoted": False,
            }
        ],
        "requires_explicit_promotion": True,
    }
    assert not db.in_transaction()

    promoted = client.post(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal/promote",
        json=_promotion_body(
            seeded,
            approved_path="reviewed/topic.md",
            reviewed_content="human reviewed knowledge\n",
        ),
    )

    approved_payload = b"human reviewed knowledge\n"
    approved_sha256 = hashlib.sha256(approved_payload).hexdigest()
    assert promoted.status_code == 200
    receipt = promoted.json()
    assert set(receipt) == {
        "profile",
        "promoted_at",
        "job_id",
        "apex_domain_id",
        "candidate_commit_oid",
        "review_epoch",
        "manifest_sha256",
        "candidate_path",
        "candidate_sha256",
        "approved_path",
        "previous_approved_sha256",
        "approved_sha256",
        "approved_bytes",
        "reviewed_generic_attestation",
    }
    assert receipt | {"promoted_at": "ignored"} == {
        "profile": "aichiver-site-ai-knowledge-promotion-v1",
        "promoted_at": "ignored",
        "job_id": seeded.job_id,
        "apex_domain_id": 1,
        "candidate_commit_oid": seeded.candidate_commit_oid,
        "review_epoch": REVIEW_EPOCH,
        "manifest_sha256": seeded.manifest_sha256,
        "candidate_path": "principles/candidate.md",
        "candidate_sha256": seeded.candidate_sha256,
        "approved_path": "reviewed/topic.md",
        "previous_approved_sha256": None,
        "approved_sha256": approved_sha256,
        "approved_bytes": len(approved_payload),
        "reviewed_generic_attestation": True,
    }
    assert (
        console.knowledge_proposals.approved_root / "reviewed" / "topic.md"
    ).read_bytes() == approved_payload
    assert not db.in_transaction()

    refreshed = client.get(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal",
        params={
            **_identity_query(seeded),
            "expected_manifest_sha256": seeded.manifest_sha256,
        },
    )
    repeated = client.post(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal/promote",
        json=_promotion_body(
            seeded,
            approved_path="reviewed/topic.md",
            reviewed_content="human reviewed knowledge\n",
        ),
    )

    assert refreshed.status_code == 200
    assert refreshed.json()["topics"] == [
        {
            "candidate_path": "principles/candidate.md",
            "candidate_sha256": seeded.candidate_sha256,
            "content": "candidate knowledge\n",
            "suggested_approved_path": "principles/candidate.md",
            "expected_approved_sha256": None,
            "promoted": True,
        }
    ]
    # Replaying the exact promotion is an idempotent journal recovery.
    assert repeated.status_code == 200
    assert repeated.json() == receipt
    assert not db.in_transaction()


def test_empty_proposal_is_a_valid_explicit_noop_review_snapshot(api) -> None:
    client, db, console = api
    seeded = _seed_review_proposal(db, console, empty=True)

    response = client.get(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal",
        params=_identity_query(seeded),
    )

    assert response.status_code == 200
    assert response.json()["topics"] == []
    assert response.json()["requires_explicit_promotion"] is True
    assert not db.in_transaction()


def test_promotion_enforces_the_reviewed_approved_file_compare_and_swap(api) -> None:
    client, db, console = api
    seeded = _seed_review_proposal(db, console, extra_topic=True)
    approved_path = "principles/shared.md"
    first = client.post(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal/promote",
        json=_promotion_body(
            seeded,
            approved_path=approved_path,
            reviewed_content="first reviewed value\n",
        ),
    )
    second_content = b"second candidate knowledge\n"
    stale = _promotion_body(
        seeded,
        approved_path=approved_path,
        reviewed_content="second reviewed value\n",
    )
    stale.update(
        candidate_path="principles/second.md",
        candidate_sha256=hashlib.sha256(second_content).hexdigest(),
    )

    second = client.post(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal/promote",
        json=stale,
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert (
        console.knowledge_proposals.approved_root / approved_path
    ).read_bytes() == b"first reviewed value\n"
    assert not db.in_transaction()


@pytest.mark.parametrize(
    "query_update",
    [
        {"apex_domain_id": 2},
        {"candidate_commit_oid": "stale-opaque-commit"},
        {"review_epoch": REVIEW_EPOCH + 1},
        {"expected_manifest_sha256": "f" * 64},
    ],
)
def test_inspect_rejects_every_stale_review_identity_component(
    api,
    query_update: dict[str, object],
) -> None:
    client, db, console = api
    seeded = _seed_review_proposal(db, console)
    query = _identity_query(seeded)
    query.update(query_update)

    response = client.get(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal",
        params=query,
    )

    assert response.status_code == 409
    assert not db.in_transaction()


def test_missing_job_is_not_found_and_missing_snapshot_is_a_hidden_conflict(
    api,
) -> None:
    client, db, console = api
    missing = client.get(
        "/api/site-ai/jobs/123456/knowledge-proposal",
        params={
            "apex_domain_id": 1,
            "candidate_commit_oid": "opaque-commit",
            "review_epoch": 1,
        },
    )
    seeded = _seed_review_proposal(db, console, seal=False)
    unavailable = client.get(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal",
        params=_identity_query(seeded),
    )

    assert missing.status_code == 404
    assert unavailable.status_code == 409
    assert unavailable.json() == {
        "detail": ("Site-AI knowledge proposal snapshot is unavailable or inconsistent")
    }
    assert str(console.knowledge_proposals.root) not in unavailable.text
    assert not db.in_transaction()


@pytest.mark.parametrize(
    ("update", "expected_status"),
    [
        ({"reviewed_generic_attestation": False}, 422),
        ({"candidate_sha256": "A" * 64}, 422),
        ({"review_epoch": 1 << 63}, 422),
        ({"reviewed_content": "🙂" * 2049}, 422),
        ({"approved_path": "../outside.md"}, 400),
        ({"reviewed_content": " "}, 400),
        ({"unexpected": True}, 422),
    ],
)
def test_promotion_rejects_invalid_or_unattested_requests(
    api,
    update: dict[str, object],
    expected_status: int,
) -> None:
    client, db, console = api
    seeded = _seed_review_proposal(db, console)
    body = _promotion_body(
        seeded,
        approved_path="reviewed/topic.md",
        reviewed_content="human reviewed knowledge\n",
    )
    body.update(update)

    response = client.post(
        f"/api/site-ai/jobs/{seeded.job_id}/knowledge-proposal/promote",
        json=body,
    )

    assert response.status_code == expected_status
    assert not (
        console.knowledge_proposals.approved_root / "reviewed/topic.md"
    ).exists()
    assert not db.in_transaction()


class _SeededProposal:
    def __init__(
        self,
        *,
        job_id: int,
        candidate_commit_oid: str,
        manifest_sha256: str,
        candidate_sha256: str,
    ) -> None:
        self.job_id = job_id
        self.candidate_commit_oid = candidate_commit_oid
        self.manifest_sha256 = manifest_sha256
        self.candidate_sha256 = candidate_sha256


def _seed_review_proposal(
    db: Session,
    console: SiteAiConsoleService,
    *,
    seal: bool = True,
    empty: bool = False,
    extra_topic: bool = False,
) -> _SeededProposal:
    apex = db.get(ApexDomain, 1)
    assert apex is not None
    apex.pending_site_ai_package_id = 1
    apex.site_ai_package_waiting = True
    job = LlmJob(
        apex_domain_id=1,
        target_package_id=1,
        operation="reuse",
        # Materialize the Git commit before entering a state that requires it.
        state="generating",
        claim_epoch=REVIEW_EPOCH,
    )
    db.add(job)
    db.flush()
    job_id = int(job.id)
    candidate = console.layout.candidate_workspace(str(job_id), REVIEW_EPOCH)
    candidate.mkdir(parents=True)
    (candidate / "router.py").write_text("candidate revision\n", encoding="utf-8")
    committed = console.repository.commit_candidate(
        package_id=1,
        job_id=str(job_id),
        claim_epoch=REVIEW_EPOCH,
        expected_current=None,
        base_commit=None,
    )
    job.state = "awaiting_review"
    job.candidate_commit_oid = committed.commit_oid
    db.commit()

    content = b"candidate knowledge\n"
    candidate_sha256 = hashlib.sha256(content).hexdigest()
    manifest_sha256 = "0" * 64
    if seal:
        proposal_round = KnowledgeProposalRound(
            job_id=job_id,
            apex_domain_id=1,
            review_epoch=REVIEW_EPOCH,
        )
        workspace = console.knowledge_proposals.prepare(proposal_round)
        if not empty:
            principles = workspace / "principles"
            principles.mkdir()
            (principles / "candidate.md").write_bytes(content)
            if extra_topic:
                (principles / "second.md").write_bytes(b"second candidate knowledge\n")
        console.knowledge_proposals.bind_candidate(
            proposal_round.bind(committed.commit_oid),
            expected_commit_oid=None,
        )
        proposal = console.knowledge_proposals.seal(
            proposal_round.bind(committed.commit_oid),
            captured_at=CAPTURED_AT,
        )
        manifest_sha256 = proposal.manifest_sha256
    return _SeededProposal(
        job_id=job_id,
        candidate_commit_oid=committed.commit_oid,
        manifest_sha256=manifest_sha256,
        candidate_sha256=candidate_sha256,
    )


def _identity_query(seeded: _SeededProposal) -> dict[str, object]:
    return {
        "apex_domain_id": 1,
        "candidate_commit_oid": seeded.candidate_commit_oid,
        "review_epoch": REVIEW_EPOCH,
    }


def _promotion_body(
    seeded: _SeededProposal,
    *,
    approved_path: str,
    reviewed_content: str,
) -> dict[str, object]:
    return {
        "apex_domain_id": 1,
        "candidate_commit_oid": seeded.candidate_commit_oid,
        "review_epoch": REVIEW_EPOCH,
        "manifest_sha256": seeded.manifest_sha256,
        "candidate_path": "principles/candidate.md",
        "candidate_sha256": seeded.candidate_sha256,
        "approved_path": approved_path,
        "reviewed_content": reviewed_content,
        "expected_approved_sha256": None,
        "reviewed_generic_attestation": True,
    }
