from __future__ import annotations

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

import sqlalchemy as sa

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import DiscoveredLinkReference, UrlCandidate

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)
from aichiver.db import url_persistence
from aichiver.db import batching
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
    db.add(SiteAiPackage(id=0))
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


@pytest.mark.parametrize("include_new", [False, True])
def test_discovery_reuses_verified_identities_before_persisting_new_urls(
    postgres_session_factory: sessionmaker[Session],
    postgres_database_engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    include_new: bool,
) -> None:
    from aichiver.packages.context import urls as context_urls

    known = [f"https://discovery.example/known-{index}" for index in range(2)]
    with postgres_session_factory() as db:
        _seed_default_package(db)
        saved = _direct_urls(db).submit_many(UrlCandidate(url) for url in known)
        db.commit()
    creating = ["https://discovery.example/new"] if include_new else []
    targets = known + creating
    persisted = []
    original = context_urls.get_or_create_urls

    def record_creations(db, creations, **options):
        persisted.extend(item.identity.canonical_url for item in creations)
        return original(db, creations, **options)

    monkeypatch.setattr(context_urls, "get_or_create_urls", record_creations)
    with postgres_session_factory() as db:
        with _counted_statements(postgres_database_engine) as statements:
            result = _direct_urls(db).submit_discovered(
                DiscoveredLinkReference(url) for url in targets
            )
        db.commit()
    assert persisted == creating
    assert [item.url_id for item in result.submissions[:2]] == [item.url_id for item in saved]
    assert [item.outcome for item in result.submissions] == ["existing"] * 2 + ["inserted"] * len(creating)
    reads = [statement for statement in statements if statement.lstrip().startswith("SELECT")]
    # URLs just read as absent are inserted without a second identity lookup.
    assert sum("FROM get_urls" in statement for statement in reads) == 1, reads
    if not include_new:
        # Admission reads current routing state, not a second copy of URL identity.
        routing_reads = [statement for statement in reads if "JOIN site_ai_packages" in statement]
        assert len(routing_reads) == 1
        identity_reads = [statement for statement in reads if statement not in routing_reads]
        for table in ("apex_domains", "full_domains", "get_urls"):
            assert sum(f"FROM {table}" in statement for statement in identity_reads) == 1, (table, identity_reads)


def test_mixed_batch_keeps_existing_state_and_seeds_only_new_rows(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        urls = _direct_urls(db)
        urls.submit(UrlCandidate("https://mixed.example/kept", score=7))
        db.commit()

    with postgres_session_factory() as db:
        urls = _direct_urls(db)
        results = urls.submit_many(
            (
                UrlCandidate("https://mixed.example/kept", score=99),
                UrlCandidate("https://other.example/new", score=11),
                UrlCandidate("https://mixed.example/new", score=13),
            )
        )
        db.commit()

    assert [item.outcome for item in results] == ["existing", "inserted", "inserted"]
    with postgres_session_factory() as db:
        states = {
            str(url.path): db.get(GetUrlState, int(url.id))
            for url in db.scalars(sa.select(GetUrl))
        }
        assert states["/kept"].score == 7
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
        urls.submit(UrlCandidate("https://race.example/kept", score=7))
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
                UrlCandidate("https://race.example/kept", score=99),
                UrlCandidate("https://race.example/fresh", score=21),
            )
        )
        db.commit()

    assert [item.outcome for item in results] == ["existing", "inserted"]
    with postgres_session_factory() as db:
        states = {
            str(url.path): db.get(GetUrlState, int(url.id))
            for url in db.scalars(sa.select(GetUrl))
        }
        assert states["/kept"].score == 7
        assert states["/fresh"].score == 21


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


@pytest.mark.parametrize("discovered", [False, True])
def test_digest_collision_fails_closed_on_the_exact_path(
    postgres_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    discovered: bool,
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
            if discovered:
                urls.submit_discovered((DiscoveredLinkReference(
                    "https://collide.example/second",
                ),))
            else:
                urls.submit(UrlCandidate("https://collide.example/second"))
        db.rollback()


def test_post_digest_collision_fails_closed_on_the_exact_path(
    postgres_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with postgres_session_factory() as db:
        _seed_default_package(db)
        url_persistence.get_or_create_post_url(
            db, "https://collide.example/first", request_content_type="application/json",
        )
        db.commit()

    shared_digest = url_identity_module.path_digest("/first")
    monkeypatch.setattr(url_identity_module, "path_digest", lambda _path: shared_digest)
    with postgres_session_factory() as db:
        with pytest.raises(UrlIdentityCollisionError):
            url_persistence.get_or_create_post_url(
                db, "https://collide.example/second", request_content_type="application/json",
            )
        db.rollback()


@pytest.mark.parametrize("discovered", [False, True])
def test_existing_url_without_its_state_row_fails_closed(
    postgres_session_factory: sessionmaker[Session],
    discovered: bool,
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
            if discovered:
                _direct_urls(db).submit_discovered((DiscoveredLinkReference(
                    "https://orphan.example/page",
                ),))
            else:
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


def test_existing_read_matches_only_this_batch_identity(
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
            histories = urls._read_existing(
                _prepare_candidates((url_identity(url), 0) for url in wanted)
            )
        assert {url: histories[url].url_id for url in wanted} == {
            url: int(find_get_url_by_identity(db, url).id) for url in wanted
        }

    # Matching on (full_domain_id, is_https, path_digest) keeps the candidate
    # set at one row per requested URL instead of an apex-set by path-set product.
    assert max(fetched) <= len(wanted)


@pytest.mark.parametrize("size", [511, 512, 513])
def test_sql_batch_boundary_preserves_all_identities_and_input_order(
    postgres_session_factory, postgres_database_engine, size,
) -> None:
    targets = ["https://batch.example/root"] + [
        f"https://node-{i}.batch.example/page-{i}" for i in range(size - 1)
    ]
    identity_bind_counts = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if " IN (" in statement and (
            "get_urls.path_digest" in statement or "full_domains.subdomain" in statement
        ):
            identity_bind_counts.append(len(parameters))

    event.listen(postgres_database_engine, "before_cursor_execute", record)
    try:
        with postgres_session_factory() as db:
            _seed_default_package(db)
            urls = _direct_urls(db)
            inserted = urls.submit_many(UrlCandidate(url, score=i % 101) for i, url in enumerate(targets))
            db.commit()
            state = db.get(GetUrlState, inserted[0].url_id)
            state.processing_completed_count = 2
            db.commit()

            wanted = list(reversed(targets)) + targets[:2]
            existing = urls.submit_many(UrlCandidate(url, score=99) for url in wanted)
            histories = urls._read_existing(_prepare_candidates((url_identity(url), 0) for url in wanted))
            assert [r.canonical_url for r in existing] == wanted
            assert [r.outcome for r in existing] == ["existing"] * size + ["duplicate"] * 2
            assert {r.url_id for r in inserted} == {h.url_id for h in histories.values()}
            scores = urls.get_states([r.url_id for r in existing])
            expected = {r.url_id: i % 101 for i, r in enumerate(inserted)}
            assert [s.score for s in scores] == [expected[r.url_id] for r in existing]
            assert db.scalar(sa.select(sa.func.count(GetUrl.id))) == size
            assert db.scalar(sa.select(sa.func.count(GetUrlState.url_id))) == size
            db.commit()
    finally:
        event.remove(postgres_database_engine, "before_cursor_execute", record)
    assert identity_bind_counts
    assert max(identity_bind_counts) <= 3 * batching.SQL_BATCH_SIZE


@pytest.mark.parametrize("table", ["apex_domains", "full_domains", "get_urls"])
def test_later_insert_batch_failure_preserves_savepoint_atomicity(
    postgres_session_factory, postgres_database_engine, monkeypatch, table,
) -> None:
    monkeypatch.setattr(batching, "SQL_BATCH_SIZE", 2)
    with postgres_session_factory() as db:
        _seed_default_package(db)
        _direct_urls(db).submit(UrlCandidate("https://kept.example/kept"))
        db.commit()

    calls = 0

    def fail_second(conn, cursor, statement, parameters, context, executemany):
        nonlocal calls
        if statement.startswith(f"INSERT INTO {table} "):
            calls += 1
            if calls == 2:
                raise RuntimeError("injected later SQL batch failure")

    targets = (
        [f"https://batch-{i}.com/new-{i}" for i in range(5)]
        if table == "apex_domains" else
        [f"https://node-{i}.batch.example/new-{i}" for i in range(5)]
    )
    with postgres_session_factory() as db:
        event.listen(postgres_database_engine, "before_cursor_execute", fail_second)
        try:
            with pytest.raises(RuntimeError, match="later SQL batch"):
                get_or_create_urls(db, [UrlCreation(url_identity(url)) for url in targets])
        finally:
            event.remove(postgres_database_engine, "before_cursor_execute", fail_second)
        assert _paths_with_state(db) == {"/kept": True}
        if table != "get_urls":
            model = ApexDomain if table == "apex_domains" else FullDomain
            assert db.scalar(sa.select(sa.func.count(model.id))) == 1
        _assert_root_still_commits_a_later_url(db)
    assert calls == 2
    with postgres_session_factory() as db:
        assert _paths_with_state(db) == {"/kept": True, "/after": True}


def test_state_locks_are_globally_ordered_across_sql_batches(
    postgres_session_factory, postgres_database_engine, monkeypatch,
) -> None:
    monkeypatch.setattr(batching, "SQL_BATCH_SIZE", 2)
    targets = [f"https://locks.example/{x}" for x in ["z", "a", "m", "c", "x"]]
    with postgres_session_factory() as db:
        _seed_default_package(db)
        for url in targets:
            get_or_create_urls(db, [UrlCreation(url_identity(url))])
        db.commit()

    locks = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "get_url_states" in statement and "FOR UPDATE" in statement:
            locks.extend(sorted(parameters.values()))

    event.listen(postgres_database_engine, "before_cursor_execute", record)
    try:
        with postgres_session_factory() as db:
            get_or_create_urls(db, [UrlCreation(url_identity(url)) for url in reversed(targets)], lock_state=True)
            db.commit()
    finally:
        event.remove(postgres_database_engine, "before_cursor_execute", record)
    assert len(locks) == 5
    assert locks == sorted(set(locks))


def test_overlapping_writers_deduplicate_across_sql_batches(
    postgres_session_factory, monkeypatch,
) -> None:
    monkeypatch.setattr(batching, "SQL_BATCH_SIZE", 2)
    targets = [f"https://concurrent.example/{i}" for i in range(6)]
    with postgres_session_factory() as db:
        _seed_default_package(db)
        get_or_create_urls(db, [UrlCreation(url_identity(targets[0]))])
        db.commit()
    ready = Barrier(2)

    def write(urls):
        with postgres_session_factory() as db:
            db.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
            ready.wait(timeout=10)
            result = get_or_create_urls(db, [UrlCreation(url_identity(url)) for url in urls], lock_state=True)
            identities = {row.row.path: row.row.id for row in result}
            inserted = sum(row.inserted for row in result)
            db.commit()
            return identities, inserted

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write, urls) for urls in (targets, list(reversed(targets)))]
        results = [future.result(timeout=20) for future in futures]
    assert results[0][0] == results[1][0]
    assert sum(result[1] for result in results) == 5
    with postgres_session_factory() as db:
        assert len(_paths_with_state(db)) == 6
        assert all(_paths_with_state(db).values())
