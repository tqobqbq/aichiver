from __future__ import annotations

from contextlib import contextmanager

import pytest

import sqlalchemy as sa

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import UrlCandidate

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)
from aichiver.db import url_persistence
import aichiver.url_identity as url_identity_module
from aichiver.packages.context.parent import OperationLearning
from aichiver.db.url_persistence import UrlCreation, UrlIdentityCollisionError, UrlStateMissingError, get_or_create_urls
from aichiver.url_identity import url_identity
from aichiver.packages.context.urls import (
    DirectUrls,
    _prepare_candidates,
)
from aichiver.db.url_persistence import find_get_url_by_identity

pytestmark = pytest.mark.integration


def _direct_urls(db: Session, *, decision=lambda _url: True) -> DirectUrls:
    class _Registry:
        def can_admit_many(self, *, package_id: int, urls: list[str]) -> list[bool]:
            del package_id
            return [decision(url) for url in urls]

    return DirectUrls(
        db,
        packages=_Registry(),
        learning=OperationLearning(None, None),
    )


def _seed_default_package(db: Session) -> None:
    db.add(SiteAiPackage(id=0, is_active=True))
    db.commit()


@contextmanager
def _counted_statements(engine: sa.Engine):
    """Record one entry per driver round trip, executemany included."""

    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        del conn, cursor, parameters, context, executemany
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


@contextmanager
def _fetched_rows(engine: sa.Engine):
    """Record how many rows each SELECT actually handed back to the client."""

    counts: list[int] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        del conn, parameters, context, executemany
        if statement.lstrip().upper().startswith("SELECT"):
            counts.append(cursor.rowcount)

    event.listen(engine, "after_cursor_execute", record)
    try:
        yield counts
    finally:
        event.remove(engine, "after_cursor_execute", record)


def test_submission_statement_count_stays_flat_as_the_batch_grows(
    postgres_session_factory: sessionmaker[Session],
    postgres_database_engine: sa.Engine,
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)

    counts: dict[int, int] = {}
    for size in (1, 2, 8, 32):
        with postgres_session_factory() as db:
            urls = _direct_urls(db)
            with _counted_statements(postgres_database_engine) as statements:
                results = urls.submit_many(
                    UrlCandidate(
                        f"https://batch-{size}.example/page-{index}",
                        score=index,
                    )
                    for index in range(size)
                )
            db.commit()
        assert [item.outcome for item in results] == ["inserted"] * size
        counts[size] = len(statements)

    assert len(set(counts.values())) == 1, counts


def test_mixed_batch_keeps_existing_state_and_seeds_only_new_rows(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db)
        urls.submit(UrlCandidate("https://mixed.example/kept", score=7, topic_score=8))
        db.commit()

    with postgres_session_factory() as db:
        urls = _direct_urls(db)
        results = urls.submit_many(
            (
                UrlCandidate("https://mixed.example/kept", score=99, topic_score=99),
                UrlCandidate("https://other.example/new", score=11, topic_score=12),
                UrlCandidate("https://mixed.example/new", score=13, topic_score=14),
            )
        )
        db.commit()

    assert [item.outcome for item in results] == ["existing", "inserted", "inserted"]
    with postgres_session_factory() as db:
        states = {
            str(url.path): db.get(GetUrlState, int(url.id))
            for url in db.scalars(sa.select(GetUrl))
        }
        assert (states["/kept"].score, states["/kept"].topic_score) == (7, 8)
        assert states["/new"].score in {11, 13}
        assert db.scalar(sa.select(sa.func.count(ApexDomain.id))) == 2
        assert db.scalar(sa.select(sa.func.count(FullDomain.id))) == 2


def test_suppressed_conflict_still_persists_the_rest_of_the_batch(
    postgres_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db)
        urls.submit(UrlCandidate("https://race.example/kept", score=7, topic_score=8))
        db.commit()

    original = url_persistence._select_get_urls
    hidden = False

    def hide_once(db, keys):
        nonlocal hidden
        if hidden:
            return original(db, keys)
        hidden = True
        return {}

    monkeypatch.setattr(url_persistence, "_select_get_urls", hide_once)
    with postgres_session_factory() as db:
        urls = _direct_urls(db)
        results = urls.submit_many(
            (
                UrlCandidate("https://race.example/kept", score=99, topic_score=99),
                UrlCandidate("https://race.example/fresh", score=21, topic_score=22),
            )
        )
        db.commit()

    assert [item.outcome for item in results] == ["existing", "inserted"]
    with postgres_session_factory() as db:
        states = {
            str(url.path): db.get(GetUrlState, int(url.id))
            for url in db.scalars(sa.select(GetUrl))
        }
        assert (states["/kept"].score, states["/kept"].topic_score) == (7, 8)
        assert (states["/fresh"].score, states["/fresh"].topic_score) == (21, 22)


def test_rejected_candidate_is_decided_before_any_row_is_written(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db, decision=lambda url: url.endswith("/allowed"))
        results = urls.submit_many(
            (
                UrlCandidate("https://gate.example/allowed"),
                UrlCandidate("https://denied.example/blocked"),
            )
        )
        db.commit()

    assert [item.outcome for item in results] == ["inserted", "rejected"]
    with postgres_session_factory() as db:
        assert db.scalar(sa.select(sa.func.count(GetUrl.id))) == 1
        # Admission runs before persistence, so a denied apex is never created.
        assert db.scalar(
            sa.select(sa.func.count(ApexDomain.id)).where(
                ApexDomain.apex_hostname == "denied.example"
            )
        ) == 0


def test_root_and_subdomain_identities_resolve_in_one_batch(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    targets = (
        "https://roots.com/a",
        "https://www.roots.com/a",
        "https://deep.nested.roots.com/a",
        "https://other.com/a",
    )
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db)
        results = urls.submit_many(UrlCandidate(url) for url in targets)
        db.commit()

    assert [item.outcome for item in results] == ["inserted"] * len(targets)
    with postgres_session_factory() as db:
        bindings = [
            (str(row.apex_hostname), row.subdomain)
            for row in db.execute(
                sa.select(ApexDomain.apex_hostname, FullDomain.subdomain).join(
                    FullDomain, FullDomain.apex_domain_id == ApexDomain.id
                )
            )
        ]
        assert sorted(bindings, key=lambda item: (item[0], item[1] or "")) == [
            ("other.com", None),
            ("roots.com", None),
            ("roots.com", "deep.nested"),
            ("roots.com", "www"),
        ]


def test_digest_collision_fails_closed_on_the_exact_path(
    postgres_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db)
        urls.submit(UrlCandidate("https://collide.example/first"))
        db.commit()

    shared_digest = url_identity_module.path_digest("/first")
    monkeypatch.setattr(
        url_identity_module,
        "path_digest",
        lambda _path: shared_digest,
    )
    with postgres_session_factory() as db:
        urls = _direct_urls(db)
        with pytest.raises(UrlIdentityCollisionError):
            urls.submit(UrlCandidate("https://collide.example/second"))
        db.rollback()


def test_existing_url_without_its_state_row_fails_closed(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db)
        result = urls.submit(UrlCandidate("https://orphan.example/page"))
        db.commit()
        url_id = result.url_id

    with postgres_session_factory() as db:
        db.execute(sa.delete(GetUrlState).where(GetUrlState.url_id == url_id))
        db.commit()

    with postgres_session_factory() as db:
        with pytest.raises(UrlStateMissingError, match="1:1 state row"):
            get_or_create_urls(
                db,
                (UrlCreation(url_identity("https://orphan.example/page")),),
            )
        db.rollback()


def _paths_with_state(db: Session) -> dict[str, bool]:
    return {
        str(path): state_id is not None
        for path, state_id in db.execute(
            sa.select(GetUrl.path, GetUrlState.url_id).outerjoin(
                GetUrlState, GetUrlState.url_id == GetUrl.id
            )
        )
    }


def _assert_root_still_commits_a_later_url(db: Session) -> None:
    (later,) = get_or_create_urls(
        db, (UrlCreation(url_identity("https://later.example/after")),)
    )
    assert later.inserted
    db.commit()


def test_missing_state_rolls_back_urls_this_batch_inserted(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        result = _direct_urls(db).submit(UrlCandidate("https://orphan.example/old"))
        db.commit()
        db.execute(sa.delete(GetUrlState).where(GetUrlState.url_id == result.url_id))
        db.commit()

    with postgres_session_factory() as db:
        with pytest.raises(UrlStateMissingError, match="1:1 state row"):
            get_or_create_urls(
                db,
                (
                    UrlCreation(url_identity("https://orphan.example/new")),
                    UrlCreation(url_identity("https://orphan.example/old")),
                ),
            )
        _assert_root_still_commits_a_later_url(db)

    with postgres_session_factory() as db:
        assert _paths_with_state(db) == {"/old": False, "/after": True}


def test_collision_rolls_back_urls_this_batch_inserted(
    postgres_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        _direct_urls(db).submit(UrlCandidate("https://collide.example/first"))
        db.commit()

    shared_digest = url_identity_module.path_digest("/first")
    with monkeypatch.context() as patch:
        patch.setattr(url_identity_module, "path_digest", lambda _path: shared_digest)
        batch = (
            UrlCreation(url_identity("https://fresh-collide.example/new")),
            UrlCreation(url_identity("https://collide.example/second")),
        )
    with postgres_session_factory() as db:
        with pytest.raises(UrlIdentityCollisionError):
            get_or_create_urls(db, batch)
        _assert_root_still_commits_a_later_url(db)

    with postgres_session_factory() as db:
        assert _paths_with_state(db) == {"/first": True, "/after": True}


def test_history_read_matches_only_this_batch_identity(
    postgres_session_factory: sessionmaker[Session],
    postgres_database_engine: sa.Engine,
) -> None:
    hosts = [f"host{index}.com" for index in range(4)]
    paths = [f"/page{index}" for index in range(4)]
    with postgres_session_factory() as db:
        _seed_default_package(db)
        _direct_urls(db).submit_many(
            UrlCandidate(f"https://{host}{path}") for host in hosts for path in paths
        )
        db.commit()

    wanted = [f"https://{host}/page{index}" for index, host in enumerate(hosts)]
    with postgres_session_factory() as db:
        urls = _direct_urls(db)
        with _fetched_rows(postgres_database_engine) as fetched:
            histories = urls._read_histories(
                _prepare_candidates(UrlCandidate(url) for url in wanted)
            )
        assert {url: histories[url].url_id for url in wanted} == {
            url: int(find_get_url_by_identity(db, url).id) for url in wanted
        }

    # Matching on (full_domain_id, is_https, path_digest) keeps the candidate
    # set at one row per requested URL instead of an apex-set by path-set product.
    assert max(fetched) <= len(wanted)
