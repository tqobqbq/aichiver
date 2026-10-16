from __future__ import annotations

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from aichiver.application.platform.display_counts import compute_display_counts
from aichiver.db.enums import LlmOperation, LlmState
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    LlmJob,
    SiteAiPackage,
)
from aichiver.url_identity import path_digest


def _add_url(
    db: Session,
    *,
    apex_hostname: str,
    path: str,
    suppression_reason: str | None = None,
    last_processing_error_kind: str | None = None,
) -> GetUrl:
    apex = ApexDomain(
        apex_hostname=apex_hostname,
        site_ai_package_id=0,
        site_ai_package_waiting=False,
    )
    db.add(apex)
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    url = GetUrl(
        full_domain_id=domain.id,
        is_https=True,
        path_digest=path_digest(path),
        path=path,
    )
    db.add(url)
    db.flush()
    db.add(
        GetUrlState(
            url_id=url.id,
            suppression_reason=suppression_reason,
            last_processing_error_kind=last_processing_error_kind,
        )
    )
    db.commit()
    return url


def test_display_counts_separate_suppressed_failed_and_eligible_urls(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        db.add(SiteAiPackage(id=0, is_active=True))
        db.commit()
        assert compute_display_counts(db).to_payload()["frontier"] == {
            "total": 0,
            "eligible": 0,
            "suppressed": 0,
            "failed": 0,
        }

        _add_url(db, apex_hostname="eligible.example", path="/one")
        _add_url(
            db,
            apex_hostname="suppressed.example",
            path="/two",
            suppression_reason="search-results",
        )
        _add_url(
            db,
            apex_hostname="failed.example",
            path="/three",
            last_processing_error_kind="timeout",
        )

        assert compute_display_counts(db).to_payload()["frontier"] == {
            "total": 3,
            "eligible": 2,
            "suppressed": 1,
            "failed": 1,
        }


def test_display_counts_track_only_unfinished_jobs_when_terminal_jobs_are_retained(
    postgres_database_engine: Engine,
) -> None:
    states = (
        (LlmState.QUEUED, True),
        (LlmState.GENERATING, True),
        (LlmState.VALIDATING, True),
        (LlmState.AWAITING_REVIEW, True),
        (LlmState.PUBLISHING, True),
        (LlmState.SUCCEEDED, False),
        (LlmState.FAILED, False),
        (LlmState.CANCELLED, False),
        (LlmState.REJECTED, False),
    )
    with Session(postgres_database_engine) as db:
        db.add(SiteAiPackage(id=0, is_active=True))
        db.commit()
        assert compute_display_counts(db).unfinished_job_count == 0

        unfinished_count = 0
        for identifier, (state, unfinished) in enumerate(states, start=1):
            db.add(SiteAiPackage(id=identifier, is_active=False))
            db.flush()
            db.add(
                ApexDomain(id=identifier, apex_hostname=f"job-{identifier}.example")
            )
            db.flush()
            db.add(
                LlmJob(
                    apex_domain_id=identifier,
                    target_package_id=identifier,
                    operation=LlmOperation.CREATE,
                    state=state,
                    candidate_commit_oid="candidate",
                    activation_expected_current_package_id=(
                        0 if state == LlmState.PUBLISHING else None
                    ),
                )
            )
            db.commit()
            unfinished_count += unfinished
            assert (
                compute_display_counts(db).unfinished_job_count == unfinished_count
            ), state

        assert compute_display_counts(db).package_total == 10
