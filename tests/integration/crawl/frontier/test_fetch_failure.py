"""Confirmed transport facts survive later package failures without stale overwrites.

Each database-backed SDK call commits its own stage, so the package's opening
INSERT and a confirmed success observation persist whatever follows.
"""

from datetime import UTC, datetime
import time

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlResult

from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import ApexDomain, GetUrlState
from aichiver.packages.contracts import (
    FetchFailureObservation, FetchObservation, PackageCallTimedOut,
)
from aichiver.time import decode_project_second
from tests.integration.crawl.frontier.test_learning_postgres_composition import (
    _deployment,
    _seed_urls,
)
from tests.integration.crawl.frontier.test_runner import _add_url, _runner


@pytest.fixture
def db(postgres_session_factory):
    _seed_urls(postgres_session_factory)
    with postgres_session_factory() as session:
        yield session


_FETCH_ROUTER = """
import time
from site_package_sdk import FetchRequest, ProcessUrlResult, UrlProcessState
from site_package_sdk.aio import db
from site_package_sdk.defaults.fetch import fetch_url_hook

async def select(url, function_name, kwargs):
    request = kwargs['request']
    await db.execute("INSERT INTO package_effects VALUES ('attempt')")
    state = UrlProcessState(request, fetch_request=FetchRequest(request.url))
    if '/success-first/' in request.url:
        await fetch_url_hook(None, state)
    try:
        await fetch_url_hook(None, state)
    except Exception:
        if '/success-last/' in request.url:
            await fetch_url_hook(None, state)
            return ProcessUrlResult.completed()
        if request.url.endswith('/deadline'):
            # Blocking the loop leaves the host no cooperative stop: it ends this Cell.
            time.sleep(60)
        if request.url.endswith('/caught'):
            return ProcessUrlResult.deferred('retry', retry_after_seconds=30)
        if request.url.endswith('/completed'):
            return ProcessUrlResult.completed()
        raise
"""


@pytest.mark.parametrize("caught", [False, True])
def test_real_cell_fetch_failure_is_independent_of_package_transaction(
    postgres_database_engine, postgres_session_factory, tmp_path, caught,
):
    url = "https://fetch.example/" + ("caught" if caught else "raised")
    (url_id,) = _seed_urls(postgres_session_factory, url)
    previous_success = decode_project_second(100)
    with postgres_session_factory() as session:
        session.execute(text("CREATE TABLE package_effects (value TEXT NOT NULL)"))
        state = session.get(GetUrlState, url_id)
        state.last_fetch_attempted_at = previous_success
        state.last_fetch_success_at = previous_success
        state.last_http_status = 200
        session.commit()
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path,
        learning_enabled=False, transport_failure=True,
    ) as (runner, _learning, _runtime):
        (tmp_path / "source" / "router.py").write_text(_FETCH_ROUTER)
        with postgres_session_factory() as session:
            result = runner.run_next(session)
            assert result["status"] == "failed", result
        with postgres_session_factory() as session:
            state = session.get(GetUrlState, url_id)
            assert state.last_fetch_attempted_at > previous_success
            assert state.last_fetch_success_at == previous_success
            assert state.last_http_status is None
            assert state.last_fetch_error_kind == GetUrlErrorKind.TIMEOUT
            assert state.last_processing_attempted_at is not None
            assert state.processing_consecutive_failures == 1
            assert session.scalar(text("SELECT count(*) FROM package_effects")) == 1


@pytest.mark.parametrize("order,outcome", [
    ("success-first", "caught"),
    ("success-first", "completed"),
    ("success-first", "raised"),
    ("success-first", "deadline"),
    ("success-last", "completed"),
    ("failure-only", "deadline"),
])
def test_multiple_fetch_attempts_and_confirmed_failure_during_deadline(
    postgres_database_engine, postgres_session_factory, tmp_path, order, outcome,
):
    url = f"https://fetch.example/{order}/{outcome}"
    (url_id,) = _seed_urls(postgres_session_factory, url)
    previous_success = decode_project_second(100)
    with postgres_session_factory() as session:
        session.execute(text("CREATE TABLE package_effects (value TEXT NOT NULL)"))
        state = session.get(GetUrlState, url_id)
        state.last_fetch_attempted_at = previous_success
        state.last_fetch_success_at = previous_success
        state.last_http_status = 201
        session.commit()
    transport_outcomes = {
        "success-first": ("success", "failure"),
        "success-last": ("failure", "success"),
        "failure-only": ("failure",),
    }[order]
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path,
        learning_enabled=False, transport_outcomes=transport_outcomes,
    ) as (runner, _learning, _runtime):
        (tmp_path / "source" / "router.py").write_text(_FETCH_ROUTER)
        with postgres_session_factory() as session:
            selected = runner.reserve_next(session)
            result = runner.execute(
                session, selected,
                deadline_monotonic=time.monotonic() + 1 if outcome == "deadline" else None,
            )
            # A call that started and then timed out is a processing failure.
            expected = "completed" if order == "success-last" else "failed"
            assert result["status"] == expected, result
        with postgres_session_factory() as session:
            state = session.get(GetUrlState, url_id)
            assert state.last_fetch_attempted_at > previous_success
            # A confirmed success stage stays recorded, even when the call fails afterwards.
            if order == "failure-only":
                assert state.last_fetch_success_at == previous_success
            else:
                assert state.last_fetch_success_at > previous_success
            if order == "success-last":
                assert state.last_http_status == 200
                assert state.last_fetch_error_kind is None
            else:
                assert state.last_http_status is None
                assert state.last_fetch_error_kind == GetUrlErrorKind.TIMEOUT
            assert state.last_processing_attempted_at is not None
            assert session.scalar(text("SELECT count(*) FROM package_effects")) == 1


class _ObservedFailure:
    def __init__(self, *, caught=False, concurrent=None):
        self.caught = caught
        self.concurrent = concurrent
        self.calls = 0

    def call(self, _package, _entry, _function, kwargs, *, observations, **_options):
        self.calls += 1
        if self.concurrent is not None:
            self.concurrent()
        observations.fetch_failure = FetchFailureObservation(
            kwargs["request"].url_id,
            datetime.now(UTC).replace(microsecond=0),
            GetUrlErrorKind.TIMEOUT,
        )
        if self.caught:
            return ProcessUrlResult.deferred("retry", retry_after_seconds=30)
        raise TimeoutError("transport failed")


_ACK_LOST_ROUTER = """
from site_package_sdk import FetchRequest, ProcessUrlResult, UrlProcessState
from site_package_sdk.defaults.fetch import fetch_url_hook

async def select(url, function_name, kwargs):
    state = UrlProcessState(kwargs['request'], fetch_request=FetchRequest(url))
    try:
        await fetch_url_hook(None, state)  # success: its stage lands, the acknowledgement is lost
    except OSError:
        pass
    try:
        await fetch_url_hook(None, state)  # transport failure
    except Exception:
        return ProcessUrlResult.deferred('retry', retry_after_seconds=30)
"""


def _first_commit_ack_lost() -> type[Session]:
    """The first fetch-success stage lands but loses its acknowledgement."""

    class FirstCommitAckLost(Session):
        lost = False

        def commit(self):
            # Response classification now commits before the complete transfer.
            # Inject at the fetch-success stage, not at its earlier type stage.
            has_success = self.scalar(select(GetUrlState.last_fetch_success_at).where(
                GetUrlState.last_fetch_success_at.is_not(None),
            ).limit(1)) is not None
            super().commit()
            if has_success and not FirstCommitAckLost.lost:
                FirstCommitAckLost.lost = True
                raise OSError("COMMIT acknowledgement lost")

    return FirstCommitAckLost


def test_unknown_package_commit_cannot_advance_to_its_unconfirmed_success(
    postgres_database_engine, postgres_session_factory, tmp_path,
):
    (url_id,) = _seed_urls(postgres_session_factory, "https://fetch.example/success-first/caught")
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path,
        learning_enabled=False, transport_outcomes=("success", "failure"), session_class=_first_commit_ack_lost(),
    ) as (runner, _learning, _runtime):
        (tmp_path / "source" / "router.py").write_text(_ACK_LOST_ROUTER)
        with postgres_session_factory() as session:
            result = runner.run_next(session)
            # The success landed without a confirmed COMMIT, so it cannot advance
            # the baseline and the failure CAS refuses to overwrite it; a later scan retries.
            assert result["status"] == "settlement_failed", result
            assert "fetch facts changed during the call" in result["error"]
            state = session.get(GetUrlState, url_id, populate_existing=True)
            assert state.last_http_status == 200
            assert state.last_fetch_error_kind is None
            assert state.last_processing_attempted_at is None


@pytest.mark.parametrize("field,new_value", [
    ("last_fetch_attempted_at", decode_project_second(201)),
    ("last_fetch_success_at", decode_project_second(202)),
    ("last_http_status", 204),
    ("last_fetch_error_kind", GetUrlErrorKind.NETWORK_ERROR),
])
@pytest.mark.parametrize("caught", [False, True])
def test_stale_fetch_cas_preserves_every_new_fact_and_rolls_back_processing(
    db, field, new_value, caught,
):
    url = _add_url(db, apex_hostname="stale.example", path="/page")
    url_id = url.id
    engine = db.get_bind()

    def concurrent_update():
        from sqlalchemy.orm import Session
        with Session(engine) as other:
            state = other.get(GetUrlState, url_id)
            setattr(state, field, new_value)
            other.commit()

    runtime = _ObservedFailure(caught=caught, concurrent=concurrent_update)
    runner = _runner(db, runtime=runtime, flush_every=100)

    selection = runner.reserve_next(db)
    assert runner.execute(db, selection)["status"] == "settlement_failed"
    state = db.get(GetUrlState, url_id, populate_existing=True)
    assert getattr(state, field) == new_value
    assert state.last_processing_attempted_at is None
    assert state.last_processing_error_kind is None
    assert state.processing_consecutive_failures == 0
    assert db.scalar(select(ApexDomain)).failure_count == 0
    assert runtime.calls == 1


@pytest.mark.parametrize("caught", [False, True])
def test_settlement_commit_ack_loss_releases_the_url_without_repeating_the_package(
    db, caught, monkeypatch,
):
    url = _add_url(db, apex_hostname="ack-loss.example", path="/page")
    url_id = url.id
    runtime = _ObservedFailure(caught=caught)
    runner = _runner(db, runtime=runtime, flush_every=100)
    selection = runner.reserve_next(db)
    commit = db.commit

    def lost_ack():
        commit()
        raise OSError("COMMIT acknowledgement lost")

    monkeypatch.setattr(db, "commit", lost_ack)
    assert runner.execute(db, selection)["status"] == "settlement_failed"
    assert runtime.calls == 1
    state = db.get(GetUrlState, url_id, populate_existing=True)
    assert state.last_fetch_error_kind == GetUrlErrorKind.TIMEOUT
    assert (state.last_processing_attempted_at is None) == caught
    assert all(runner.status()[lane]["in_flight_count"] == 0 for lane in ("new_lane", "recrawl_lane"))


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("newer_observation", [False, True])
def test_self_committed_success_advances_failure_cas_without_overwriting_newer_fetch(
    db, interrupted, newer_observation,
):
    url = _add_url(db, apex_hostname="multi.example", path="/page")
    url_id = url.id
    engine = db.get_bind()
    attempted = datetime.now(UTC).replace(microsecond=0)

    class Runtime:
        def call(self, *args, observations, **kwargs):
            from sqlalchemy.orm import Session
            with Session(engine) as package:
                state = package.get(GetUrlState, url_id)
                state.last_fetch_attempted_at = attempted
                state.last_fetch_success_at = attempted
                state.last_http_status = 200
                package.commit()
            observations.committed_fetch_observation = FetchObservation(url_id, attempted, 200, attempted)
            observations.fetch_failure = FetchFailureObservation(url_id, attempted, GetUrlErrorKind.TIMEOUT)
            if newer_observation:
                with Session(engine) as other:
                    other.get(GetUrlState, url_id).last_http_status = 204
                    other.commit()
            if interrupted:
                raise PackageCallTimedOut("result received during deadline grace")
            return ProcessUrlResult.deferred("retry", retry_after_seconds=30)

    runner = _runner(db, runtime=Runtime(), flush_every=100)

    result = runner.run_next(db)
    assert result["status"] == (
        "settlement_failed" if newer_observation else "cancelled" if interrupted else "deferred"
    ), result
    state = db.get(GetUrlState, url_id, populate_existing=True)
    assert state.last_http_status == (204 if newer_observation else None)
    assert state.last_fetch_error_kind == (None if newer_observation else GetUrlErrorKind.TIMEOUT)
    assert state.last_fetch_success_at == attempted
    assert state.last_processing_attempted_at is None
