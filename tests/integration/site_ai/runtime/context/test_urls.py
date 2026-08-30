from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from threading import Barrier, Event

import sqlalchemy as sa

from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import UrlCandidate, UrlScoreConflict

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)

from aichiver.site_ai.runtime.context.urls import (
    DirectUrls,
    TargetApexIdentity,
)
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
)

from aichiver.storage.shared import find_get_url_by_identity, get_or_create_url

from aichiver.url_identity import canonical_wire_url


class _Handler:
    def __init__(self, decision) -> None:
        self._decision = decision

    def can_admit_url(self, url: str):
        return self._decision(url)


class _Registry:
    def __init__(self, decision) -> None:
        self._decision = decision
        self.calls: list[tuple[int, TargetApexIdentity, str]] = []

    def route_for_url(self, *, package_id: int, ctx: object, url: str):
        assert isinstance(ctx, TargetApexIdentity)
        canonical = canonical_wire_url(url)
        self.calls.append((package_id, ctx, canonical))
        return object(), canonical, _Handler(self._decision)


def _direct_urls(
    db: Session,
    *,
    decision=lambda _url: True,
    current_url_id: int | None = None,
) -> tuple[DirectUrls, _Registry]:
    registry = _Registry(decision)
    return (
        DirectUrls(
            db,
            packages=registry,
            target_context_factory=lambda identity: identity,
            learning=UNAVAILABLE_LEARNING,
            feedback_leases=UNAVAILABLE_FAST_FEEDBACK_LEASES,
            current_url_id=current_url_id,
        ),
        registry,
    )


def _seed_default_package(db: Session, *other_ids: int) -> None:
    db.add_all(
        SiteAiPackage(
            id=package_id,
            is_active=True,
            current_commit_oid=(
                None if package_id == 0 else f"package-{package_id}-commit"
            ),
        )
        for package_id in (0, *other_ids)
    )
    db.flush()


def test_submit_postgresql_concurrent_unknown_identity_converges(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        db.commit()

    decisions = Barrier(2)

    def submit(score: int):
        def admit(_url: str) -> bool:
            decisions.wait(timeout=10)
            return True

        with postgres_session_factory() as db:
            urls, registry = _direct_urls(db, decision=admit)
            result = urls.submit(
                UrlCandidate(
                    "https://concurrent-unknown.example/resource",
                    score=score,
                    topic_score=score + 1,
                    uncertainty=score + 2,
                )
            )
            db.commit()
            return result, registry.calls

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = (executor.submit(submit, 10), executor.submit(submit, 20))
        outcomes = [future.result(timeout=20) for future in futures]

    results = [item[0] for item in outcomes]
    assert {result.outcome for result in results} == {"inserted", "existing"}
    assert results[0].url_id == results[1].url_id
    assert all(
        calls[0][0] == 0 and calls[0][1].apex_domain_id is None
        for _result, calls in outcomes
    )
    with postgres_session_factory() as db:
        assert db.scalar(sa.select(sa.func.count(ApexDomain.id))) == 1
        assert db.scalar(sa.select(sa.func.count(FullDomain.id))) == 1
        assert db.scalar(sa.select(sa.func.count(GetUrl.id))) == 1
        assert db.scalar(sa.select(sa.func.count(GetUrlState.url_id))) == 1
        apex = db.scalar(sa.select(ApexDomain))
        assert apex is not None
        assert apex.site_ai_package_id == 0
        state = db.scalar(sa.select(GetUrlState))
        assert state is not None
        assert (state.score, state.topic_score, state.uncertainty) in {
            (10, 11, 12),
            (20, 21, 22),
        }


def test_submit_postgresql_unknown_decision_survives_concurrent_custom_bind(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db, 7)
        db.commit()

    decision_complete = Event()
    binding_committed = Event()

    def admit(_url: str) -> bool:
        decision_complete.set()
        assert binding_committed.wait(timeout=10)
        return True

    def submit():
        with postgres_session_factory() as db:
            urls, registry = _direct_urls(db, decision=admit)
            result = urls.submit(
                UrlCandidate("https://concurrently-bound.example/first")
            )
            db.commit()
            return result, registry.calls

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(submit)
        try:
            assert decision_complete.wait(timeout=10)
            with postgres_session_factory() as binder:
                binder.add(
                    ApexDomain(
                        apex_hostname="concurrently-bound.example",
                        site_ai_package_id=7,
                    )
                )
                binder.commit()
        finally:
            binding_committed.set()
        first, first_calls = future.result(timeout=20)

    assert first.outcome == "inserted"
    assert first_calls[0][0] == 0
    assert first_calls[0][1].apex_domain_id is None
    with postgres_session_factory() as db:
        apex = db.scalar(
            sa.select(ApexDomain).where(
                ApexDomain.apex_hostname == "concurrently-bound.example"
            )
        )
        assert apex is not None
        assert apex.site_ai_package_id == 7
        assert (
            find_get_url_by_identity(
                db,
                "https://concurrently-bound.example/first",
            )
            is not None
        )

        urls, registry = _direct_urls(db)
        second = urls.submit(UrlCandidate("https://concurrently-bound.example/second"))
        db.commit()
        assert second.outcome == "inserted"
        assert registry.calls[0][0] == 7
        assert registry.calls[0][1].apex_domain_id == int(apex.id)


def test_submit_postgresql_existing_binding_decision_survives_rebind(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db, 7, 8)
        apex = ApexDomain(
            apex_hostname="rebound.example",
            site_ai_package_id=7,
        )
        db.add(apex)
        db.commit()
        apex_id = int(apex.id)

    decision_complete = Event()
    rebind_committed = Event()

    def admit(_url: str) -> bool:
        decision_complete.set()
        assert rebind_committed.wait(timeout=10)
        return True

    def submit():
        with postgres_session_factory() as db:
            urls, registry = _direct_urls(db, decision=admit)
            result = urls.submit(UrlCandidate("https://rebound.example/first"))
            db.commit()
            return result, registry.calls

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(submit)
        try:
            assert decision_complete.wait(timeout=10)
            with postgres_session_factory() as binder:
                assert (
                    binder.execute(
                        sa.update(ApexDomain)
                        .where(ApexDomain.id == apex_id)
                        .values(site_ai_package_id=8)
                    ).rowcount
                    == 1
                )
                binder.commit()
        finally:
            rebind_committed.set()
        first, first_calls = future.result(timeout=20)

    assert first.outcome == "inserted"
    assert first_calls[0][0] == 7
    assert first_calls[0][1].apex_domain_id == apex_id
    with postgres_session_factory() as db:
        urls, registry = _direct_urls(db)
        second = urls.submit(UrlCandidate("https://rebound.example/second"))
        db.commit()
        assert second.outcome == "inserted"
        assert registry.calls[0][0] == 8
        assert registry.calls[0][1].apex_domain_id == apex_id


def test_update_scores_postgresql_two_writers_have_one_cas_winner(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        url = get_or_create_url(db, "https://score-cas.example/article")
        db.commit()
        url_id = int(url.id)

    writers_ready = Barrier(2)

    def update_scores(score: int):
        with postgres_session_factory() as db:
            urls, _registry = _direct_urls(db)
            writers_ready.wait(timeout=10)
            try:
                state = urls.update_scores(
                    url_id,
                    expected_score_version=0,
                    score=score,
                    topic_score=score + 1,
                    one_hop_score=score + 3,
                    uncertainty=score + 2,
                )
            except UrlScoreConflict as exc:
                db.rollback()
                return "conflict", exc.current
            db.commit()
            return "updated", state

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = (
            executor.submit(update_scores, 100),
            executor.submit(update_scores, 200),
        )
        results = [future.result(timeout=20) for future in futures]

    assert sorted(outcome for outcome, _state in results) == ["conflict", "updated"]
    winner = next(state for outcome, state in results if outcome == "updated")
    conflict = next(state for outcome, state in results if outcome == "conflict")
    assert conflict == winner
    assert winner.score_version == 1
    with postgres_session_factory() as db:
        persisted = db.get(GetUrlState, url_id)
        assert persisted is not None
        assert (
            persisted.score,
            persisted.topic_score,
            persisted.one_hop_score,
            persisted.uncertainty,
            persisted.score_version,
        ) == (
            winner.score,
            winner.topic_score,
            winner.one_hop_score,
            winner.uncertainty,
            1,
        )
