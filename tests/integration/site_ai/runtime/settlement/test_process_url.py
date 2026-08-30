from __future__ import annotations

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import FetchedResponse, ProcessUrlResult

from aichiver.db.enums import ApexDomainStatus

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    SweepState,
)
from aichiver.integer_limits import SIGNED_INT32_MAX

from aichiver.site_ai.extensions.frontier import (
    FrontierSelection,
    ProcessingSettlementKind,
    build_terminal_processing_settlement,
)

from aichiver.site_ai.runtime.settlement.driver import PostgresSettlementDriver
from aichiver.site_ai.runtime.settlement.errors import OperationSelectionConflict

from aichiver.site_ai.runtime.settlement.process_url import apply_processing_settlement

from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
)

from aichiver.site_ai.runtime.protocol.operations import ProcessUrlOperation

from aichiver.site_ai.runtime.recovery import ProcessUrlSweepExpired

from aichiver.time import decode_project_second, encode_project_second
from aichiver.url_identity import path_digest



def _response(url: str, *, status_code: int | None = 200) -> FetchedResponse:
    return FetchedResponse(
        requested_url=url,
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=b"body",
        status_code=status_code,
        content_type="text/plain",
        final_url=url,
    )


def test_processing_cas_executes_against_postgres(postgres_session: Session) -> None:
    postgres_session.add(GetUrlState(url_id=7))
    postgres_session.commit()
    settlement = build_terminal_processing_settlement(
        FrontierSelection(7, 100, None, None),
        outcome=ProcessingSettlementKind.COMPLETED,
        database_now=99,
    )
    apply_processing_settlement(postgres_session, settlement)
    postgres_session.commit()
    row = (
        postgres_session.execute(
            sa.text(
                "SELECT last_processing_attempted_at, last_processing_success_at, "
                "processing_completed_count, processing_consecutive_failures "
                "FROM get_url_states WHERE url_id = 7"
            )
        )
        .mappings()
        .one()
    )
    assert dict(row) == {
        "last_processing_attempted_at": 100,
        "last_processing_success_at": 100,
        "processing_completed_count": 1,
        "processing_consecutive_failures": 0,
    }
    with pytest.raises(OperationSelectionConflict):
        apply_processing_settlement(postgres_session, settlement)
    postgres_session.rollback()


def test_processing_completed_count_saturates_without_integer_wrap(
    postgres_session: Session,
) -> None:
    postgres_session.add(
        GetUrlState(
            url_id=8,
            processing_completed_count=SIGNED_INT32_MAX,
        )
    )
    postgres_session.commit()
    settlement = build_terminal_processing_settlement(
        FrontierSelection(8, 100, None, None),
        outcome=ProcessingSettlementKind.COMPLETED,
        database_now=100,
    )

    apply_processing_settlement(postgres_session, settlement)
    postgres_session.commit()

    assert (
        postgres_session.scalar(
            sa.select(GetUrlState.processing_completed_count).where(
                GetUrlState.url_id == 8
            )
        )
        == SIGNED_INT32_MAX
    )


class _Packages:
    def route_for_url(self, **_kwargs: object) -> object:
        raise AssertionError("URL admission is not used by settlement tests")


def _production_driver(
    session: Session,
) -> tuple[PostgresSettlementDriver, DirectUrls, ProcessUrlOperation, str]:
    session.add_all(
        (
            SiteAiPackage(id=0, is_active=True),
            SweepState(
                id=1,
                cursor=0,
                sweep_started_at=decode_project_second(1),
                fixed_tail=33,
                threshold_round=1_000_000,
                urgency_policy_version="settlement-test-v1",
            ),
        )
    )
    session.flush()
    apex = ApexDomain(
        id=31,
        apex_hostname="settlement.example",
        site_ai_package_id=0,
        status=ApexDomainStatus.ACTIVE,
        site_ai_package_waiting=False,
    )
    session.add(apex)
    session.flush()
    domain = FullDomain(id=32, apex_domain_id=31, subdomain=None)
    session.add(domain)
    session.flush()
    url = GetUrl(
        id=33,
        full_domain_id=32,
        is_https=True,
        path_digest=path_digest("/page"),
        path="/page",
    )
    session.add(url)
    session.flush()
    session.add(GetUrlState(url_id=33))
    session.commit()
    urls = DirectUrls(
        session,
        packages=_Packages(),
        target_context_factory=lambda _identity: object(),
        learning=UNAVAILABLE_LEARNING,
        feedback_leases=UNAVAILABLE_FAST_FEEDBACK_LEASES,
        current_url_id=33,
    )
    factory = sessionmaker(bind=session.get_bind(), expire_on_commit=False)
    driver = PostgresSettlementDriver(
        session,
        urls=urls,
        session_factory=factory,
    )
    operation = ProcessUrlOperation(FrontierSelection(33, 1, None, None))
    return driver, urls, operation, "https://settlement.example/page"


def test_production_process_settlement_commits_overlay_and_fetch_fact(
    postgres_session: Session,
) -> None:
    driver, urls, operation, url = _production_driver(postgres_session)
    binding = driver.load_process_url(operation)
    assert binding.request.url == url
    urls.suppress(33, "package-policy")
    driver.stage_fetch_observation(_response(url, status_code=202))

    driver.settle_process_url(operation, ProcessUrlResult.skipped("policy"))
    postgres_session.commit()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)

    assert state is not None
    assert encode_project_second(state.last_processing_attempted_at) >= 1
    assert state.last_processing_success_at is None
    assert state.processing_completed_count == 0
    assert state.suppression_reason == "package-policy"
    assert state.last_http_status == 202
    assert state.last_fetch_error_kind is None
    assert state.last_fetch_attempted_at == state.last_fetch_success_at


def test_production_fetch_observation_rolls_back_with_root_transaction(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, url = _production_driver(postgres_session)
    driver.load_process_url(operation)
    driver.stage_fetch_observation(_response(url))
    driver.settle_process_url(operation, ProcessUrlResult.completed())

    postgres_session.rollback()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)
    assert state is not None
    assert state.last_processing_attempted_at is None
    assert state.processing_completed_count == 0
    assert state.last_fetch_attempted_at is None
    assert state.last_http_status is None


def test_production_failure_uses_an_independent_short_transaction(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, _url = _production_driver(postgres_session)
    apex = postgres_session.get(ApexDomain, 31)
    assert apex is not None
    apex.apex_hostname = "must-rollback.example"
    postgres_session.flush()
    postgres_session.rollback()

    driver.record_process_url_failure(operation, ValueError("bad package"))
    postgres_session.expire_all()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)
    apex = postgres_session.get(ApexDomain, 31, populate_existing=True)

    assert state is not None and apex is not None
    assert state.last_processing_attempted_at is not None
    assert state.last_processing_success_at is None
    assert state.processing_completed_count == 0
    assert str(state.last_processing_error_kind) == "validation_error"
    assert state.processing_consecutive_failures == 1
    assert apex.apex_hostname == "settlement.example"


def test_standard_fetch_failure_commits_with_processing_failure(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, url = _production_driver(postgres_session)
    driver.load_process_url(operation)
    driver.stage_fetch_failure(url, TimeoutError("network timeout"))
    postgres_session.rollback()

    driver.record_process_url_failure(operation, TimeoutError("network timeout"))
    postgres_session.expire_all()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)

    assert state is not None
    assert state.last_processing_attempted_at is not None
    assert str(state.last_processing_error_kind) == "timeout"
    assert state.last_fetch_attempted_at is not None
    assert state.last_fetch_success_at is None
    assert str(state.last_fetch_error_kind) == "timeout"
    assert state.last_http_status is None


def test_caught_standard_fetch_failure_can_commit_with_terminal_processing(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, url = _production_driver(postgres_session)
    driver.load_process_url(operation)
    driver.stage_fetch_failure(url, ConnectionError("offline"))

    driver.settle_process_url(operation, ProcessUrlResult.completed())
    postgres_session.commit()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)

    assert state is not None
    assert state.last_processing_success_at is not None
    assert state.processing_completed_count == 1
    assert state.last_fetch_attempted_at is not None
    assert state.last_fetch_success_at is None
    assert str(state.last_fetch_error_kind) == "network_error"
    assert state.last_http_status is None


def test_caught_deferred_fetch_failure_uses_a_fetch_only_short_transaction(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, url = _production_driver(postgres_session)
    driver.load_process_url(operation)
    driver.stage_fetch_failure(url, TimeoutError("later"))
    postgres_session.rollback()

    driver.record_deferred_fetch_failure(operation)
    postgres_session.expire_all()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)

    assert state is not None
    assert state.last_processing_attempted_at is None
    assert state.processing_completed_count == 0
    assert state.last_fetch_attempted_at is not None
    assert state.last_fetch_success_at is None
    assert str(state.last_fetch_error_kind) == "timeout"


def test_fetch_baseline_conflict_rolls_back_processing_failure_too(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, url = _production_driver(postgres_session)
    driver.load_process_url(operation)
    driver.stage_fetch_failure(url, TimeoutError("stale"))
    postgres_session.rollback()

    factory = sessionmaker(bind=postgres_session.get_bind(), expire_on_commit=False)
    with factory() as concurrent:
        state = concurrent.get(GetUrlState, 33)
        assert state is not None
        state.last_fetch_attempted_at = decode_project_second(2)
        state.last_fetch_error_kind = None
        concurrent.commit()

    with pytest.raises(OperationSelectionConflict, match="standard fetch failure"):
        driver.record_process_url_failure(operation, TimeoutError("stale"))

    postgres_session.expire_all()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)
    assert state is not None
    assert state.last_processing_attempted_at is None
    assert encode_project_second(state.last_fetch_attempted_at) == 2


def test_old_sweep_failure_transaction_is_fenced_after_rollover(
    postgres_session: Session,
) -> None:
    driver, _urls, operation, _url = _production_driver(postgres_session)
    sweep = postgres_session.get(SweepState, 1)
    assert sweep is not None
    sweep.sweep_started_at = decode_project_second(2)
    postgres_session.commit()

    with pytest.raises(ProcessUrlSweepExpired, match="expired sweep"):
        driver.record_process_url_failure(operation, ValueError("late failure"))

    postgres_session.expire_all()
    state = postgres_session.get(GetUrlState, 33, populate_existing=True)
    assert state is not None
    assert state.last_processing_attempted_at is None
    assert state.processing_completed_count == 0
    assert state.processing_consecutive_failures == 0
