from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
import random
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from scripts.system.script_base import ScriptBase
from webarchiver.db.codebooks import clear_codebook_caches, content_type_codes
from webarchiver.capture.base import CaptureResult
from webarchiver.capture.budget import BudgetExhausted
from webarchiver.candidate_discovery.config import (
    FastFeedbackProbabilities,
    policy_from_json,
)
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.candidate_discovery.pipeline import DiscoveredUrlIngestor
from webarchiver.candidate_discovery.types import CandidateScore, UrlCandidate
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlerScript,
    FullDomain,
    GetCapture,
    GetUrl,
    ScriptTrial,
)
from webarchiver.db.session import Base, SavepointSettlementError
from webarchiver.script_api import (
    capture_routed_url,
    flush_database_writes,
    lookup_url,
    render_routed_url,
    submit_url,
    submit_urls,
)
from webarchiver.script_runtime import url_pool as url_pool_module
from webarchiver.script_runtime.binding import (
    ArtifactPersistenceIdentity,
    CapturePersistenceUnitOfWork,
    CaptureSettlementReceipt,
    ScriptRuntime,
    ScriptWriteBudgetExceeded,
    StoredArtifactTrace,
    bind_runtime,
    current_runtime,
)
from webarchiver.capture.persistence import CapturePersistenceIdentity, capture_is_persisted
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.script_runtime.contracts import CaptureDeferred, UrlDecision, UrlState
from webarchiver.script_runtime.routing import RoutedScript
from webarchiver.script_runtime.url_pool import (
    MAX_URL_BATCH_BIND_PARAMETERS,
    UrlOperationPool,
    UrlWriteBudgetExceeded,
    UrlWriteSetFull,
)
from webarchiver.storage.shared import (
    ArtifactReuseIntegrityError,
    get_or_create_url,
    persisted_url_identity,
)


def _capture_receipt(capture_id: int) -> CaptureSettlementReceipt:
    return CaptureSettlementReceipt(
        capture=CapturePersistenceIdentity("get", capture_id, "0" * 64),
        artifacts=(),
    )


def _artifact_receipt(artifact_id: int) -> ArtifactPersistenceIdentity:
    return ArtifactPersistenceIdentity(
        artifact_id=artifact_id,
        file_id=artifact_id,
        offset=0,
        size_bytes=0,
        content_hash="2d06800538d394c2b9c3310185a2b4c1",
    )


class _Resolver:
    def __init__(self, receive_url, *, module=None) -> None:
        self.module = module or SimpleNamespace(receive_url=receive_url)
        self.calls: list[str] = []

    def resolve(self, db, url: str, *, route_script_id=None) -> RoutedScript:
        _ = db, route_script_id
        self.calls.append(url)
        return RoutedScript(
            route_script_id=7,
            script_id=11,
            script_path=Path("/tmp/site_packages/7/0.py"),
            module=self.module,
        )


def _db() -> tuple[object, Session]:
    clear_codebook_caches()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return engine, Session(engine)


class _TrackingUrlOperationPool(UrlOperationPool):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.flushed_batch_sizes: list[int] = []

    def flush_with_history(self, db):
        self.flushed_batch_sizes.append(int(self.status()["pending_rows"]))
        return super().flush_with_history(db)


def _ingest_scored_urls(
    db: Session,
    runtime: ScriptRuntime,
    urls: tuple[str, ...],
    *,
    page_admit_safety_limit: int = 300,
):
    policy = policy_from_json(
        {
            "version": "test-bounded-discovery",
            "admit_threshold": 10,
            "admit_floor": 1,
            "page_admit_safety_limit": page_admit_safety_limit,
            "fast_feedback_probabilities": FastFeedbackProbabilities(0.0, 0.0, 0.0).as_dict(),
        }
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=random.Random(0))

    def extract(_context) -> list[UrlCandidate]:
        return [
            UrlCandidate(
                url=url,
                source_url="https://source.example/",
                source_attr="href",
                source_selector="a[href]",
                raw_value=url,
            )
            for url in urls
        ]

    def evaluate(candidate: UrlCandidate, _context) -> UrlCandidate:
        candidate.score = CandidateScore(priority_score=80, feature_vector=(1,))
        return candidate

    with bind_runtime(runtime):
        return ingestor.ingest_html_links(
            ScriptContext(db=db, script_id=3),
            source_url="https://source.example/",
            html="<a href='/ignored'>ignored</a>",
            topic_profile=None,
            source_page_score=0,
            extract_candidates=extract,
            evaluate_candidate=evaluate,
        )


def test_stored_artifact_trace_is_shared_with_child_and_checkpointed() -> None:
    runtime = ScriptRuntime(
        db=object(),  # type: ignore[arg-type]
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        rate_limiter=SimpleNamespace(),
    )
    root_checkpoint = runtime.stored_artifact_checkpoint()
    runtime.record_stored_artifact_id(5)
    child_checkpoint = runtime.stored_artifact_checkpoint()
    child = runtime.child(
        script_id=11,
        script_path="/tmp/child.py",
        action="capture",
        url="https://example.test/child",
    )

    child.record_stored_artifact_id(7)

    assert child.stored_artifacts is runtime.stored_artifacts
    assert runtime.stored_artifact_ids_since(root_checkpoint) == (5, 7)
    assert child.stored_artifact_ids_since(child_checkpoint) == (7,)


def test_custom_table_budget_is_root_shared_and_checkpointed() -> None:
    runtime = ScriptRuntime(
        db=object(),  # type: ignore[arg-type]
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        rate_limiter=SimpleNamespace(),
    )
    checkpoint = runtime.custom_table_uow.checkpoint()
    child = runtime.child(
        script_id=11,
        script_path="/tmp/child.py",
        action="capture",
        url="https://example.test/child",
    )

    child.custom_table_uow.reserve_write(rows=2, bytes_=50)
    child.custom_table_uow.reserve_mutation(1)

    assert child.custom_table_uow is runtime.custom_table_uow
    assert runtime.custom_table_uow.write_rows == 2
    assert runtime.custom_table_uow.write_bytes == 50
    assert runtime.custom_table_uow.mutation_rows == 1

    runtime.custom_table_uow.restore(checkpoint)

    assert runtime.custom_table_uow.checkpoint() == checkpoint


def test_capture_and_artifact_root_ledgers_enforce_hard_row_budgets() -> None:
    captures = CapturePersistenceUnitOfWork(max_rows=1)
    captures.record_platform_store(_capture_receipt(1))
    with pytest.raises(ScriptWriteBudgetExceeded, match="Capture persistence"):
        captures.record_platform_store(_capture_receipt(2))

    artifacts = StoredArtifactTrace(max_rows=1)
    artifacts.record(_artifact_receipt(1))
    with pytest.raises(ScriptWriteBudgetExceeded, match="Artifact receipt"):
        artifacts.record(_artifact_receipt(2))


def test_stored_artifact_trace_index_tracks_ensure_restore_and_clear() -> None:
    trace = StoredArtifactTrace()
    first = _artifact_receipt(1)
    second = _artifact_receipt(2)
    trace.ensure(first)
    trace.ensure(first)
    checkpoint = trace.checkpoint()
    trace.ensure(second)

    trace.restore(checkpoint)
    trace.ensure(second)
    assert trace.returned_ids == [1, 2]

    conflicting = ArtifactPersistenceIdentity(
        artifact_id=1,
        file_id=9,
        offset=0,
        size_bytes=0,
        content_hash=first.content_hash,
    )
    with pytest.raises(ArtifactReuseIntegrityError, match="metadata changed"):
        trace.ensure(conflicting)

    trace.clear()
    trace.ensure(conflicting)
    assert trace.returned_ids == [1]


def test_script_function_api_routes_then_batches_duplicate_urls() -> None:
    engine, db = _db()
    resolver = _Resolver(lambda url, **_: UrlDecision.accept(url, resource_kind="html"))
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=resolver,
    )
    try:
        with bind_runtime(runtime):
            first = submit_url("https://target.example/a", score=10)
            second = submit_url("https://target.example/a", score=80)
            pending = lookup_url("https://target.example/a")
            ids = flush_database_writes()

        assert first.accepted and second.accepted
        assert first.route_script_id == 7
        assert pending is not None and pending.pending
        assert len(ids) == 1
        row = db.query(GetUrl).one()
        assert row.score == 80
        assert resolver.calls == ["https://target.example/a", "https://target.example/a"]
    finally:
        db.close()
        engine.dispose()


def test_submit_url_savepoint_release_waits_for_outer_commit() -> None:
    engine, db = _db()
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
    )
    try:
        with bind_runtime(runtime):
            result = submit_url(
                "https://target.example/outer-rollback",
                require_id=True,
            )

        assert result.accepted and isinstance(result.url_id, int)
        assert db.query(GetUrl).count() == 1

        db.rollback()

        assert db.query(GetUrl).count() == 0
        assert db.query(FullDomain).count() == 0
        assert db.query(ApexDomain).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_submit_url_uncertain_savepoint_release_aborts_root(
    monkeypatch,
) -> None:
    engine, db = _db()
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
    )
    real_begin_nested = db.begin_nested
    wrapped = False

    class ReleasedThenFailed:
        def __init__(self, savepoint) -> None:
            self._savepoint = savepoint

        @property
        def is_active(self) -> bool:
            return self._savepoint.is_active

        def commit(self) -> None:
            self._savepoint.commit()
            raise RuntimeError("client lost RELEASE acknowledgement")

        def rollback(self) -> None:
            self._savepoint.rollback()

    def begin_nested():
        nonlocal wrapped
        savepoint = real_begin_nested()
        if wrapped:
            return savepoint
        wrapped = True
        return ReleasedThenFailed(savepoint)

    monkeypatch.setattr(db, "begin_nested", begin_nested)
    try:
        runtime.custom_table_uow.reserve_write(rows=1, bytes_=32)
        with bind_runtime(runtime), pytest.raises(
            SavepointSettlementError,
            match="release was uncertain",
        ):
            submit_url(
                "https://target.example/uncertain-release",
                require_id=True,
            )

        assert db.query(GetUrl).count() == 0
        assert db.query(FullDomain).count() == 0
        assert db.query(ApexDomain).count() == 0
        assert runtime.custom_table_uow.write_rows == 0

        db.add(ApexDomain(apex_hostname="must-not-commit.test"))
        with pytest.raises(SavepointSettlementError, match="root transaction was aborted"):
            db.commit()
        db.rollback()
    finally:
        db.close()
        engine.dispose()


def test_submit_urls_flushes_every_bounded_batch_and_returns_all_ids() -> None:
    engine, db = _db()
    pool = _TrackingUrlOperationPool(max_rows=2)
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
        url_pool=pool,
    )
    urls = [f"https://target.example/{index}" for index in range(5)]
    try:
        with bind_runtime(runtime):
            results = submit_urls(urls)

        assert [result.accepted for result in results] == [True] * len(urls)
        assert all(isinstance(result.url_id, int) for result in results)
        assert len({result.url_id for result in results}) == len(urls)
        assert pool.flushed_batch_sizes == [2, 2, 1]
        assert db.query(GetUrl).count() == len(urls)
    finally:
        db.close()
        engine.dispose()


def test_url_pool_flush_reports_preinsert_history_for_all_three_classes() -> None:
    engine, db = _db()
    unfetched = get_or_create_url(db, "https://target.example/unfetched")
    fetched = get_or_create_url(db, "https://target.example/fetched")
    fetched.last_success_at = datetime.now(UTC)
    db.commit()
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
    )
    new_url = "https://target.example/new"
    try:
        for url in (unfetched.original_url, new_url, fetched.original_url):
            runtime.url_pool.stage(url)

        admissions = runtime.url_pool.flush_with_history(db)

        new = admissions[persisted_url_identity(new_url)]
        old_unfetched = admissions[persisted_url_identity(unfetched.original_url)]
        old_fetched = admissions[persisted_url_identity(fetched.original_url)]
        assert new.existed_before is False
        assert new.last_success_at_before is None
        assert old_unfetched.existed_before is True
        assert old_unfetched.last_success_at_before is None
        assert old_fetched.existed_before is True
        assert old_fetched.last_success_at_before == fetched.last_success_at

        runtime.url_pool.stage(new_url)
        second = runtime.url_pool.flush_with_history(db)[persisted_url_identity(new_url)]
        assert second.existed_before is True
        assert second.last_success_at_before is None
    finally:
        db.close()
        engine.dispose()


def test_url_pool_pending_identity_remains_new_until_first_flush() -> None:
    engine, db = _db()
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
    )
    url = "https://target.example/pending"
    try:
        runtime.url_pool.stage(url, score=10)
        runtime.url_pool.stage(url, score=80)

        admission = runtime.url_pool.flush_with_history(db)[persisted_url_identity(url)]

        assert admission.existed_before is False
        assert db.get(GetUrl, admission.url_id).score == 80
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("score", True),
        ("score", -1),
        ("score", 101),
        ("topic_score", 1.5),
        ("uncertainty", "50"),
    ],
)
def test_url_pool_rejects_invalid_score_values(field, value) -> None:
    pool = UrlOperationPool()

    with pytest.raises(ValueError, match=field):
        pool.stage("https://target.example/invalid-score", **{field: value})

    assert pool.status()["pending_rows"] == 0


def test_url_pool_bulk_upsert_merges_existing_state_atomically() -> None:
    engine, db = _db()
    url = "https://target.example/existing"
    row = get_or_create_url(db, url)
    original_first_seen = datetime(2026, 1, 2, tzinfo=UTC)
    original_last_seen = datetime(2026, 1, 3, tzinfo=UTC)
    row.first_seen_at = original_first_seen
    row.last_seen_at = original_last_seen
    row.score = 90
    row.topic_score = 80
    row.uncertainty = 7
    row.is_deleted = True
    db.commit()
    pool = UrlOperationPool()
    try:
        pool.stage(
            url,
            seen_at=datetime(2026, 1, 4, tzinfo=UTC),
            score=10,
            topic_score=20,
        )
        admission = pool.flush_with_history(db)[persisted_url_identity(url)]
        merged = db.get(GetUrl, admission.url_id)

        assert admission.existed_before is True
        assert merged.first_seen_at.replace(tzinfo=UTC) == original_first_seen
        assert merged.last_seen_at.replace(tzinfo=UTC) == datetime(
            2026,
            1,
            4,
            tzinfo=UTC,
        )
        assert merged.score == 90
        assert merged.topic_score == 80
        assert merged.uncertainty == 7
        assert merged.is_deleted is False

        pool.stage(url, uncertainty=33)
        pool.flush(db)
        assert db.get(GetUrl, admission.url_id).uncertainty == 33
    finally:
        db.close()
        engine.dispose()


def test_url_pool_normalizes_offset_seen_times_to_utc_before_staging() -> None:
    engine, db = _db()
    pool = UrlOperationPool()
    url = "https://target.example/timezones"
    early = datetime(2026, 1, 2, 1, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    late = datetime(2026, 1, 1, 18, tzinfo=timezone(-timedelta(hours=7)))
    try:
        pool.stage(url, seen_at=late)
        pool.stage(url, seen_at=early)

        pending = pool.checkpoint()[0][persisted_url_identity(url)]
        assert pending.first_seen_at == datetime(2026, 1, 1, 20, tzinfo=UTC)
        assert pending.last_seen_at == datetime(2026, 1, 2, 1, tzinfo=UTC)

        (url_id,) = pool.flush(db).values()
        row = db.get(GetUrl, url_id)
        assert row.first_seen_at.replace(tzinfo=UTC) == pending.first_seen_at
        assert row.last_seen_at.replace(tzinfo=UTC) == pending.last_seen_at
    finally:
        db.close()
        engine.dispose()


def test_url_pool_stage_enforces_row_and_byte_bounds() -> None:
    pool = UrlOperationPool(max_rows=2, max_bytes=400, max_delay_seconds=60)
    pool.stage("https://target.example/a")
    pool.stage("https://target.example/b")

    with pytest.raises(UrlWriteSetFull, match="must flush"):
        pool.stage("https://target.example/c")

    assert pool.status()["pending_rows"] == 2
    assert int(pool.status()["pending_bytes"]) <= 400

    tiny = UrlOperationPool(max_rows=2, max_bytes=128, max_delay_seconds=60)
    with pytest.raises(ValueError, match="exceeds the write-set byte limit"):
        tiny.stage("https://target.example/too-large")
    assert tiny.status()["pending_rows"] == 0


def test_url_pool_rejects_obviously_oversized_url_before_utf8_allocation() -> None:
    class EncodeMustNotRun(str):
        def encode(self, *_args, **_kwargs):
            raise AssertionError("oversized URL must be rejected before encoding")

    pool = UrlOperationPool(max_rows=2, max_bytes=256, max_delay_seconds=60)
    oversized = EncodeMustNotRun("https://target.example/" + ("x" * 256))

    with pytest.raises(ValueError, match="exceeds the write-set byte limit"):
        pool.stage(oversized)

    assert pool.status()["pending_rows"] == 0


def test_submit_urls_enforces_root_transaction_row_budget_across_flushes() -> None:
    engine, db = _db()
    pool = _TrackingUrlOperationPool(
        max_rows=1,
        max_bytes=1_000_000,
        max_total_rows=3,
        max_total_bytes=1_000_000,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
        url_pool=pool,
    )
    try:
        with bind_runtime(runtime), pytest.raises(
            UrlWriteBudgetExceeded,
            match="root script transaction",
        ):
            submit_urls(
                [f"https://target.example/{index}" for index in range(4)]
            )

        assert pool.flushed_batch_sizes == [1, 1, 1]
        assert pool.status()["submitted_rows"] == 3
        assert db.query(GetUrl).count() == 3
        db.rollback()
        assert db.query(GetUrl).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_url_pool_root_byte_budget_counts_duplicate_submissions() -> None:
    url = "https://target.example/duplicate"
    item_bytes = len(url.encode("utf-8")) + 128
    pool = UrlOperationPool(
        max_rows=2,
        max_bytes=item_bytes * 2,
        max_total_rows=10,
        max_total_bytes=item_bytes * 2,
        max_delay_seconds=60,
    )

    pool.stage(url)
    pool.stage(url)
    with pytest.raises(UrlWriteBudgetExceeded, match="URL-write budget"):
        pool.stage(url)

    assert pool.status()["pending_rows"] == 1
    assert pool.status()["submitted_rows"] == 2
    assert pool.status()["submitted_bytes"] == item_bytes * 2


def test_url_pool_rollback_discards_transaction_local_read_cache() -> None:
    engine, db = _db()
    pool = UrlOperationPool()
    url = "https://target.example/rolled-back"
    try:
        pool.stage(url)
        (url_id,) = pool.flush(db).values()
        assert pool.lookup(db, url).url_id == url_id

        db.rollback()

        assert pool.lookup(db, url) is None
    finally:
        db.close()
        engine.dispose()


def test_url_pool_flush_bulk_resolves_same_full_domain_once_per_batch(monkeypatch) -> None:
    engine, db = _db()
    pool = UrlOperationPool()
    resolve_calls: list[frozenset[tuple[str, str | None]]] = []
    real_resolve = url_pool_module._upsert_full_domain_batch

    def tracked_resolve(db_arg, domain_batches, *, max_bind_parameters):
        resolve_calls.append(frozenset(domain_batches))
        return real_resolve(
            db_arg,
            domain_batches,
            max_bind_parameters=max_bind_parameters,
        )

    monkeypatch.setattr(url_pool_module, "_upsert_full_domain_batch", tracked_resolve)
    try:
        urls = [f"https://batch.example.com/page-{index}" for index in range(12)]
        for url in urls:
            pool.stage(url)

        flushed = pool.flush(db)

        assert len(flushed) == len(urls)
        assert resolve_calls == [frozenset({("example.com", "batch")})]
        assert db.query(GetUrl).count() == len(urls)
    finally:
        db.close()
        engine.dispose()


def test_url_pool_flush_preserves_both_seen_scheme_flags_for_one_host(monkeypatch) -> None:
    engine, db = _db()
    apex = ApexDomain(
        apex_hostname="example.com",
        seen_http=False,
        seen_https=False,
    )
    db.add(apex)
    db.commit()
    pool = UrlOperationPool()
    resolve_calls: list[frozenset[tuple[str, str | None]]] = []
    real_resolve = url_pool_module._upsert_full_domain_batch

    def tracked_resolve(db_arg, domain_batches, *, max_bind_parameters):
        resolve_calls.append(frozenset(domain_batches))
        return real_resolve(
            db_arg,
            domain_batches,
            max_bind_parameters=max_bind_parameters,
        )

    monkeypatch.setattr(url_pool_module, "_upsert_full_domain_batch", tracked_resolve)
    try:
        urls = (
            "http://mixed.example.com/plain",
            "https://mixed.example.com/tls",
        )
        for url in urls:
            pool.stage(url)

        pool.flush(db)
        db.refresh(apex)

        assert apex.seen_http is True
        assert apex.seen_https is True
        assert resolve_calls == [frozenset({("example.com", "mixed")})]
        assert db.query(FullDomain).count() == 1
        assert db.query(GetUrl).count() == 2
    finally:
        db.close()
        engine.dispose()


def test_url_pool_flush_resolves_distinct_subdomains_in_one_domain_batch(monkeypatch) -> None:
    engine, db = _db()
    pool = UrlOperationPool()
    resolve_calls: list[frozenset[tuple[str, str | None]]] = []
    statements: list[str] = []
    real_resolve = url_pool_module._upsert_full_domain_batch

    def tracked_resolve(db_arg, domain_batches, *, max_bind_parameters):
        resolve_calls.append(frozenset(domain_batches))
        return real_resolve(
            db_arg,
            domain_batches,
            max_bind_parameters=max_bind_parameters,
        )

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.lower())

    monkeypatch.setattr(url_pool_module, "_upsert_full_domain_batch", tracked_resolve)
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        urls = (
            "https://alpha.example.com/one",
            "https://alpha.example.com/two",
            "https://beta.example.com/three",
        )
        for url in urls:
            pool.stage(url)

        pool.flush(db)

        assert resolve_calls == [
            frozenset({("example.com", "alpha"), ("example.com", "beta")})
        ]
        assert sum("insert into apex_domains" in statement for statement in statements) == 1
        assert sum("insert into full_domains" in statement for statement in statements) == 1
        assert sum("insert into get_urls" in statement for statement in statements) == 1
        assert sum(
            statement.lstrip().startswith("select") and "from get_urls" in statement
            for statement in statements
        ) == 0
        assert {row.subdomain for row in db.query(FullDomain).all()} == {"alpha", "beta"}
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
        db.close()
        engine.dispose()


def test_url_pool_mixed_batch_inserts_new_and_updates_conflicts_in_bulk() -> None:
    engine, db = _db()
    existing_urls = tuple(f"https://mixed.example.com/existing-{index}" for index in range(4))
    new_urls = tuple(f"https://mixed.example.com/new-{index}" for index in range(4))
    for url in existing_urls:
        get_or_create_url(db, url)
    db.commit()
    pool = UrlOperationPool()
    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.lower())

    try:
        for url in (*existing_urls, *new_urls):
            pool.stage(url, score=40)

        event.listen(engine, "before_cursor_execute", record_statement)
        try:
            admissions = pool.flush_with_history(db)
        finally:
            event.remove(engine, "before_cursor_execute", record_statement)

        assert {
            url: admissions[persisted_url_identity(url)].existed_before
            for url in (*existing_urls, *new_urls)
        } == {
            **dict.fromkeys(existing_urls, True),
            **dict.fromkeys(new_urls, False),
        }
        get_url_statements = [
            statement for statement in statements if "insert into get_urls" in statement
        ]
        assert len(get_url_statements) == 2
        assert sum("do nothing" in statement for statement in get_url_statements) == 1
        assert sum("do update" in statement for statement in get_url_statements) == 1
        assert sorted(statement.count("), (") for statement in get_url_statements) == [3, 7]
        assert not any(
            statement.lstrip().startswith("select") and "from get_urls" in statement
            for statement in statements
        )
    finally:
        db.close()
        engine.dispose()


def test_url_pool_domain_dependency_batch_splits_root_and_subdomain_partial_indexes() -> None:
    engine, db = _db()
    pool = UrlOperationPool()
    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        urls = (
            "https://example.net/root",
            "https://www.example.net/subdomain",
        )
        for url in urls:
            pool.stage(url)

        flushed = pool.flush(db)

        assert len(flushed) == 2
        assert db.query(ApexDomain).count() == 1
        assert {row.subdomain for row in db.query(FullDomain).all()} == {None, "www"}
        assert sum("insert into apex_domains" in statement for statement in statements) == 1
        # The two partial unique indexes require separate conflict targets.
        assert sum("insert into full_domains" in statement for statement in statements) == 2
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
        db.close()
        engine.dispose()


def test_url_pool_domain_batch_revives_soft_deleted_rows_without_losing_scheme_flags() -> None:
    engine, db = _db()
    deleted_at = datetime.now(UTC)
    apex = ApexDomain(
        apex_hostname="example.org",
        seen_http=False,
        seen_https=True,
        is_deleted=True,
        deleted_at=deleted_at,
    )
    db.add(apex)
    db.flush()
    root = FullDomain(
        apex_domain_id=apex.id,
        subdomain=None,
        is_deleted=True,
        deleted_at=deleted_at,
    )
    child = FullDomain(
        apex_domain_id=apex.id,
        subdomain="api",
        is_deleted=True,
        deleted_at=deleted_at,
    )
    db.add_all([root, child])
    db.commit()
    # Populate the identity map before the DML RETURNING statements execute.
    # The assertions after flush must observe those statements' authoritative
    # values without an explicit refresh or an expiration-triggered SELECT.
    assert (apex.seen_http, apex.seen_https, apex.is_deleted, apex.deleted_at) == (
        False,
        True,
        True,
        deleted_at.replace(tzinfo=None),
    )
    assert all(row.is_deleted is True for row in (root, child))
    assert all(row.deleted_at == deleted_at.replace(tzinfo=None) for row in (root, child))
    pool = UrlOperationPool()
    try:
        for url in (
            "http://example.org/root",
            "http://api.example.org/child",
        ):
            pool.stage(url)

        pool.flush(db)
        # The upsert must refresh rows already present in this Session; callers
        # should not observe stale scheme or soft-delete state after flush.
        assert apex.seen_http is True
        # Atomic existing OR excluded must preserve prior HTTPS evidence.
        assert apex.seen_https is True
        assert apex.is_deleted is False
        assert apex.deleted_at is None
        assert all(row.is_deleted is False for row in (root, child))
        assert all(row.deleted_at is None for row in (root, child))
    finally:
        db.close()
        engine.dispose()


def test_url_pool_domain_batch_failure_keeps_pending_for_rollback_and_retry(
    monkeypatch,
) -> None:
    engine, db = _db()
    pool = UrlOperationPool()
    urls = (
        "https://example.edu/root",
        "https://www.example.edu/child",
    )
    for url in urls:
        pool.stage(url)
    real_insert_urls = url_pool_module._insert_urls_ignore_conflicts
    monkeypatch.setattr(
        url_pool_module,
        "_insert_urls_ignore_conflicts",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("url insert failed")),
    )
    try:
        with pytest.raises(RuntimeError, match="url insert failed"):
            pool.flush(db)

        assert pool.status()["pending_rows"] == len(urls)
        db.rollback()
        assert db.query(ApexDomain).count() == 0
        assert db.query(FullDomain).count() == 0
        assert db.query(GetUrl).count() == 0

        monkeypatch.setattr(
            url_pool_module,
            "_insert_urls_ignore_conflicts",
            real_insert_urls,
        )
        flushed = pool.flush(db)

        assert len(flushed) == len(urls)
        assert pool.status()["pending_rows"] == 0
        assert db.query(ApexDomain).count() == 1
        assert db.query(FullDomain).count() == 2
        assert db.query(GetUrl).count() == 2
    finally:
        db.rollback()
        db.close()
        engine.dispose()


def test_url_pool_chunks_sql_by_bind_parameter_budget() -> None:
    engine, db = _db()
    get_url_inserts: list[str] = []
    insert_bind_counts: list[int] = []

    @event.listens_for(engine, "before_cursor_execute")
    def count_get_url_inserts(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        normalized = statement.lstrip().upper()
        if normalized.startswith(
            ("INSERT INTO APEX_DOMAINS", "INSERT INTO FULL_DOMAINS", "INSERT INTO GET_URLS")
        ):
            insert_bind_counts.append(len(_parameters))
        if normalized.startswith("INSERT INTO GET_URLS"):
            get_url_inserts.append(statement)

    pool = UrlOperationPool(
        max_rows=10,
        max_bind_parameters=24,
        max_delay_seconds=3_600,
    )
    urls = [f"https://binds.example/item-{index}" for index in range(5)]
    try:
        for url in urls:
            pool.stage(url)

        assert len(pool.flush(db)) == len(urls)
        assert len(get_url_inserts) == 3
        assert insert_bind_counts
        assert max(insert_bind_counts) <= 24
    finally:
        db.rollback()
        db.close()
        engine.dispose()


def test_url_pool_rejects_bind_parameter_budget_above_platform_limit() -> None:
    with pytest.raises(ValueError, match="cannot exceed the platform hard limit"):
        UrlOperationPool(
            max_bind_parameters=MAX_URL_BATCH_BIND_PARAMETERS + 1
        )


def test_url_pool_domain_batch_fails_closed_for_unsupported_dialect() -> None:
    class UnsupportedDb:
        @staticmethod
        def get_bind():
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

    pool = UrlOperationPool()
    pool.stage("https://unsupported.example/path")

    with pytest.raises(RuntimeError, match="unsupported for mysql"):
        pool.flush(UnsupportedDb())

    assert pool.status()["pending_rows"] == 1


def test_real_discovery_batch_uses_canonical_history_and_hard_priority() -> None:
    engine, db = _db()
    canonical_url = "https://target.example/canonical"
    alias_url = "https://target.example/alias"
    new_url = "https://target.example/new"
    fetched_url = "https://target.example/fetched"
    unfetched = get_or_create_url(db, canonical_url)
    fetched = get_or_create_url(db, fetched_url)
    fetched.last_success_at = datetime.now(UTC)
    db.commit()

    def receive(url: str, **_: object) -> UrlDecision:
        return UrlDecision.accept(canonical_url if url == alias_url else url)

    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(receive),
    )
    policy = policy_from_json(
        {
            "version": "test-hard-priority",
            "admit_threshold": 10,
            "admit_floor": 1,
            "fast_feedback_probabilities": FastFeedbackProbabilities(1.0, 1.0, 1.0).as_dict(),
        }
    )
    ingestor = DiscoveredUrlIngestor(policy=policy, rng=random.Random(0))

    def extract(_context) -> list[UrlCandidate]:
        return [
            UrlCandidate(url=url, source_url="https://source.example/", source_attr="href", source_selector="a[href]", raw_value=url)
            for url in (alias_url, new_url, fetched_url)
        ]

    def evaluate(candidate: UrlCandidate, _context) -> UrlCandidate:
        candidate.score = CandidateScore(priority_score=80, feature_vector=(1,))
        return candidate

    FAST_LANE.clear(clear_callback=PENDING_TRAINING_FEATURES.clear)
    try:
        with bind_runtime(runtime):
            result = ingestor.ingest_html_links(
                ScriptContext(db=db, script_id=3),
                source_url="https://source.example/",
                html="<a href='/ignored'>ignored</a>",
                topic_profile=None,
                source_page_score=0,
                extract_candidates=extract,
                evaluate_candidate=evaluate,
            )

        by_url = {item["url"]: item for item in result.discovered}
        assert set(by_url) == {canonical_url, new_url, fetched_url}
        assert by_url[canonical_url]["fast_feedback_class"] == "existing_unfetched"
        assert by_url[new_url]["fast_feedback_class"] == "new"
        assert by_url[fetched_url]["fast_feedback_class"] == "existing_fetched"
        assert result.fast_feedback_url_id == unfetched.id
        assert result.fast_feedback["priority_class"] == "existing_unfetched"
        assert FAST_LANE.pop() == unfetched.id
        assert db.query(GetUrl).filter(GetUrl.original_url == alias_url).count() == 0
    finally:
        FAST_LANE.clear(clear_callback=PENDING_TRAINING_FEATURES.clear)
        db.close()
        engine.dispose()


def test_real_discovery_flushes_at_row_limit_without_resetting_page_safety() -> None:
    engine, db = _db()
    unfetched_url = "https://target.example/unfetched-bounded"
    fetched_url = "https://target.example/fetched-bounded"
    unfetched = get_or_create_url(db, unfetched_url)
    fetched = get_or_create_url(db, fetched_url)
    fetched.last_success_at = datetime.now(UTC)
    db.commit()
    existing_ids = {int(unfetched.id), int(fetched.id)}
    pool = _TrackingUrlOperationPool(
        max_rows=2,
        max_bytes=1_000_000,
        max_delay_seconds=3_600,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
        url_pool=pool,
    )
    urls = (
        "https://target.example/new-bounded-a",
        unfetched_url,
        "https://target.example/new-bounded-b",
        fetched_url,
        "https://target.example/new-bounded-c",
        "https://target.example/rejected-by-page-safety",
    )

    try:
        result = _ingest_scored_urls(
            db,
            runtime,
            urls,
            page_admit_safety_limit=5,
        )

        assert pool.flushed_batch_sizes == [2, 2, 1]
        assert pool.status()["pending_rows"] == 0
        assert [item["url"] for item in result.discovered] == list(urls[:5])
        ids = [item["url_id"] for item in result.discovered]
        assert all(isinstance(url_id, int) and url_id > 0 for url_id in ids)
        assert len(set(ids)) == len(ids)
        by_url = {item["url"]: item for item in result.discovered}
        assert by_url[unfetched_url]["fast_feedback_class"] == "existing_unfetched"
        assert by_url[fetched_url]["fast_feedback_class"] == "existing_fetched"
        assert {
            item["fast_feedback_class"]
            for item in result.discovered
            if item["url"] not in {unfetched_url, fetched_url}
        } == {"new"}
        overflow = next(item for item in result.diagnostics if item["url"] == urls[-1])
        assert overflow["admission_reason"] == "safety-limit"
        assert db.in_transaction()

        db.rollback()
        assert {int(row.id) for row in db.query(GetUrl).all()} == existing_ids
    finally:
        db.close()
        engine.dispose()


def test_real_discovery_flushes_at_byte_limit_and_backfills_every_id() -> None:
    engine, db = _db()
    urls = tuple(f"https://bytes.target.example/item-{index}" for index in range(5))
    pending_bytes_per_url = len(urls[0].encode("utf-8")) + 128
    assert {len(url.encode("utf-8")) for url in urls} == {len(urls[0].encode("utf-8"))}
    pool = _TrackingUrlOperationPool(
        max_rows=100,
        max_bytes=pending_bytes_per_url * 2,
        max_delay_seconds=3_600,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.accept(url)),
        url_pool=pool,
    )

    try:
        result = _ingest_scored_urls(db, runtime, urls)

        assert pool.flushed_batch_sizes == [2, 2, 1]
        ids = [item["url_id"] for item in result.discovered]
        assert len(ids) == len(urls)
        assert all(isinstance(url_id, int) and url_id > 0 for url_id in ids)
        assert len(set(ids)) == len(urls)
        assert {item["fast_feedback_class"] for item in result.discovered} == {"new"}
        assert {
            db.get(GetUrl, url_id).original_url
            for url_id in ids
            if isinstance(url_id, int)
        } == set(urls)
        assert db.in_transaction()

        db.rollback()
        assert db.query(GetUrl).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_bounded_discovery_keeps_first_page_history_for_route_aliases() -> None:
    engine, db = _db()
    aliases = (
        "https://target.example/route-alias-a",
        "https://target.example/route-alias-b",
    )
    canonical_url = "https://target.example/route-canonical"

    def receive(url: str, **_: object) -> UrlDecision:
        assert url in aliases
        return UrlDecision.accept(canonical_url)

    pool = _TrackingUrlOperationPool(
        max_rows=1,
        max_bytes=1_000_000,
        max_delay_seconds=3_600,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(receive),
        url_pool=pool,
    )

    try:
        result = _ingest_scored_urls(db, runtime, aliases)

        assert pool.flushed_batch_sizes == [1, 1]
        assert [item["url"] for item in result.discovered] == [canonical_url, canonical_url]
        assert len({item["url_id"] for item in result.discovered}) == 1
        assert [item["fast_feedback_class"] for item in result.discovered] == ["new", "new"]
        assert db.query(GetUrl).one().original_url == canonical_url
    finally:
        db.rollback()
        db.close()
        engine.dispose()


def test_rejected_target_decision_never_enters_url_pool() -> None:
    engine, db = _db()
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(lambda url, **_: UrlDecision.reject(url, reason="out_of_scope")),
    )
    try:
        with bind_runtime(runtime):
            result = submit_url("https://target.example/private")
            assert flush_database_writes() == {}
        assert not result.accepted
        assert result.decision.reason == "out_of_scope"
        assert db.query(GetUrl).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_receive_route_error_rolls_back_every_child_side_effect() -> None:
    engine, db = _db()
    side_url = "https://target.example/side-effect"

    def receive(_url: str, **_: object) -> UrlDecision:
        child = current_runtime()
        child.db.add(CrawlerScript(script_path="/tmp/rolled-back.py"))
        child.db.flush()
        child.url_pool.stage(side_url)
        child.persistence_uow.record_platform_store(_capture_receipt(999))
        child.stored_artifacts.record(_artifact_receipt(999))
        child.custom_table_uow.reserve_write(rows=1, bytes_=32)
        child.custom_table_uow.reserve_mutation(1)
        raise RuntimeError("receive failed")

    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(receive),
    )
    try:
        with bind_runtime(runtime):
            result = submit_url("https://target.example/fail")

        assert result.accepted is False
        assert result.error == "RuntimeError: receive failed"
        assert db.query(CrawlerScript).count() == 0
        assert runtime.url_pool.lookup(db, side_url) is None
        assert runtime.persistence_uow.has_pending_platform_store is False
        assert runtime.stored_artifact_ids_since(0) == ()
        assert runtime.custom_table_uow.write_rows == 0
        assert runtime.custom_table_uow.write_bytes == 0
        assert runtime.custom_table_uow.mutation_rows == 0
    finally:
        db.rollback()
        db.close()
        engine.dispose()


def test_submit_url_does_not_swallow_plan_budget_exhaustion() -> None:
    engine, db = _db()

    def receive(_url: str, **_) -> UrlDecision:
        raise BudgetExhausted("slice fetch budget spent")

    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(receive),
    )
    try:
        with bind_runtime(runtime):
            try:
                submit_url("https://target.example/budget")
            except BudgetExhausted:
                pass
            else:
                raise AssertionError("BudgetExhausted must reach PlanRunner")
    finally:
        db.close()
        engine.dispose()


def test_nested_route_binds_target_script_identity() -> None:
    engine, db = _db()
    observed: list[tuple[int, str]] = []

    def receive(url: str, **_) -> UrlDecision:
        runtime = current_runtime()
        observed.append((runtime.script_id, runtime.script_path))
        return UrlDecision.accept(url)

    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(receive),
    )
    try:
        with bind_runtime(runtime):
            assert submit_url("https://target.example/a").accepted
        assert observed == [(11, "/tmp/site_packages/7/0.py")]
    finally:
        db.close()
        engine.dispose()


def test_script_function_api_dispatches_capture_and_render_to_target_script() -> None:
    engine, db = _db()
    observed: list[tuple[str, int]] = []

    def capture_url(*, script_id: int, url: str, **_) -> dict[str, object]:
        observed.append(("capture", current_runtime().script_id))
        assert script_id == 11 and url == "https://target.example/a"
        return {"capture_kind": "get", "capture_id": 17}

    def render_url(url: str, **_) -> dict[str, object]:
        observed.append(("render", current_runtime().script_id))
        return {"html": f"<p>{url}</p>"}

    module = SimpleNamespace(
        receive_url=lambda url, **_: UrlDecision.accept(url),
        capture_url=capture_url,
        render_url=render_url,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(module.receive_url, module=module),
    )
    try:
        with bind_runtime(runtime):
            capture = capture_routed_url("https://target.example/a")
            rendered = render_routed_url("https://target.example/a")
        assert capture["capture_id"] == 17
        assert rendered["html"] == "<p>https://target.example/a</p>"
        assert observed == [("capture", 11), ("render", 11)]
    finally:
        db.close()
        engine.dispose()


def test_failed_nested_capture_restores_parent_url_buffer() -> None:
    engine, db = _db()

    class FailingScript(ScriptBase):
        codec_records = False

        def capture_providers(self):
            return ()

        def request_transport(self, request_spec):
            raise RuntimeError(f"fetch failed: {request_spec.url}")

    script = FailingScript()
    module = SimpleNamespace(
        receive_url=script.receive_url,
        capture_url=script.capture_url,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(module.receive_url, module=module),
    )
    try:
        with bind_runtime(runtime):
            assert submit_url("https://target.example/queued").accepted
            try:
                capture_routed_url("https://target.example/fails")
            except RuntimeError as exc:
                assert "fetch failed" in str(exc)
            else:
                raise AssertionError("nested capture must fail")
            assert runtime.url_pool.status()["pending_rows"] == 1
            flush_database_writes()
        assert [row.original_url for row in db.query(GetUrl).all()] == [
            "https://target.example/queued"
        ]
    finally:
        db.close()
        engine.dispose()


def test_successful_nested_standard_capture_stays_in_parent_transaction(monkeypatch) -> None:
    import webarchiver.storage.shared as shared_storage

    engine, db = _db()

    class PackStorage:
        def put_bytes(self, data: bytes, *, db, content_hash: str, content_type: str | None):
            _ = data, db, content_hash, content_type
            return SimpleNamespace(file_id=1, offset=0)

    class CapturingScript(ScriptBase):
        codec_records = False

        def capture_providers(self):
            return ()

        def request_transport(self, request_spec):
            return CaptureResult(
                request_url=request_spec.url,
                final_url=request_spec.url,
                status_code=200,
                content_type="application/octet-stream",
                raw_bytes=b"captured",
                metadata={},
            )

    script = CapturingScript()
    module = SimpleNamespace(receive_url=script.receive_url, capture_url=script.capture_url)
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(module.receive_url, module=module),
    )
    try:
        db.add_all(
            [
                ArtifactFile(id=1, written_bytes=0),
                CrawlerScript(id=3, script_path="/tmp/source.py"),
                CrawlerScript(id=11, script_path="/tmp/site_packages/7/0.py"),
            ]
        )
        db.commit()
        monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: PackStorage())

        parent_script = db.get(CrawlerScript, 3)
        parent_script.review_note = "outer transaction"
        db.flush()
        with bind_runtime(runtime):
            recorded = capture_routed_url("https://target.example/captured")

        assert recorded.kind == "get"
        assert db.in_transaction()
        assert db.query(GetCapture).count() == 1
        assert capture_is_persisted(db, capture_kind="get", capture_id=recorded.id)
        assert db.query(ScriptTrial).count() == 1
        # capture_routed_url may store several child captures. They remain
        # child-frame outcomes instead of becoming an arbitrary parent primary.
        assert runtime.primary_capture() is None

        db.commit()
        assert db.get(CrawlerScript, 3).review_note == "outer transaction"
        assert db.query(GetCapture).count() == 1
        assert capture_is_persisted(db, capture_kind="get", capture_id=recorded.id)
        assert db.query(ScriptTrial).count() == 1
    finally:
        db.close()
        engine.dispose()


def test_nested_capture_failure_after_store_rolls_back_only_child_savepoint(monkeypatch) -> None:
    import webarchiver.storage.shared as shared_storage

    engine, db = _db()

    class PackStorage:
        def put_bytes(self, data: bytes, *, db, content_hash: str, content_type: str | None):
            _ = data, db, content_hash, content_type
            return SimpleNamespace(file_id=1, offset=0)

    class FailingAfterStoreScript(ScriptBase):
        codec_records = False

        def capture_providers(self):
            return ()

        def request_transport(self, request_spec):
            return CaptureResult(
                request_url=request_spec.url,
                final_url=request_spec.url,
                status_code=200,
                content_type="application/octet-stream",
                raw_bytes=b"rolled back",
                metadata={},
            )

        def _record_url_capture_state(self, *args, **kwargs) -> None:
            super()._record_url_capture_state(*args, **kwargs)
            current_runtime().custom_table_uow.reserve_mutation(1)
            raise RuntimeError("fail after child rows were flushed")

    script = FailingAfterStoreScript()
    module = SimpleNamespace(receive_url=script.receive_url, capture_url=script.capture_url)
    runtime = ScriptRuntime(
        db=db,
        script_id=3,
        script_path="/tmp/source.py",
        scripts_root=Path("/tmp"),
        route_resolver=_Resolver(module.receive_url, module=module),
    )
    try:
        db.add_all(
            [
                ArtifactFile(id=1, written_bytes=0),
                CrawlerScript(id=3, script_path="/tmp/source.py"),
                CrawlerScript(id=11, script_path="/tmp/site_packages/7/0.py"),
            ]
        )
        db.commit()
        monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: PackStorage())

        parent_script = db.get(CrawlerScript, 3)
        parent_script.review_note = "must survive child rollback"
        db.flush()
        with bind_runtime(runtime):
            runtime.custom_table_uow.reserve_write(rows=1, bytes_=32)
            custom_table_checkpoint = runtime.custom_table_uow.checkpoint()
            assert submit_url("https://target.example/queued").accepted
            try:
                capture_routed_url("https://target.example/fails-after-store")
            except RuntimeError as exc:
                assert "fail after child rows were flushed" in str(exc)
            else:
                raise AssertionError("nested capture must fail")

            assert db.get(CrawlerScript, 3).review_note == "must survive child rollback"
            assert db.query(GetCapture).count() == 0
            assert db.query(ScriptTrial).count() == 0
            assert runtime.stored_artifact_ids_since(0) == ()
            assert runtime.custom_table_uow.checkpoint() == custom_table_checkpoint
            assert runtime.url_pool.status()["pending_rows"] == 1
            flush_database_writes()

        db.commit()
        assert [row.original_url for row in db.query(GetUrl).all()] == [
            "https://target.example/queued"
        ]
        assert db.get(CrawlerScript, 3).review_note == "must survive child rollback"
    finally:
        db.close()
        engine.dispose()


def test_default_capture_policy_reuses_fresh_success_and_defers_recent_failure() -> None:
    script = ScriptBase()
    now = datetime.now(UTC)
    fresh = UrlState(
        url="https://example.com/page",
        url_id=1,
        last_success_at=now - timedelta(seconds=10),
        last_capture_id=8,
    )
    failed = UrlState(
        url="https://example.com/page",
        url_id=1,
        last_attempted_at=now - timedelta(seconds=10),
        last_capture_id=9,
        last_error_kind="timeout",
        consecutive_failures=2,
    )

    assert script.decide_capture(fresh.url, fresh, now=now).capture_id == 8
    failure_decision = script.decide_capture(failed.url, failed, now=now)
    assert failure_decision.action == "defer"
    assert failure_decision.capture_id is None
    assert failure_decision.reason == "recent_failure_backoff"
    assert failure_decision.not_before is not None and failure_decision.not_before > now
    assert script.decide_capture(fresh.url, fresh, now=now, force=True).action == "fetch"


def test_record_writer_forces_fresh_capture_for_repeated_url_inside_ttl() -> None:
    now = datetime.now(UTC)
    fresh_state = UrlState(
        url="https://example.com/page",
        url_id=1,
        last_success_at=now,
        last_capture_id=8,
    )
    fetches: list[str] = []

    class RecordProducingScript(ScriptBase):
        def url_state(self, url: str) -> UrlState:
            assert url == fresh_state.url
            return fresh_state

        def standard_capture(self, url: str, **_kwargs: object) -> object:
            fetches.append(url)
            return {"capture_action": "fresh"}

    runtime = ScriptRuntime(
        db=object(),  # type: ignore[arg-type]
        script_id=3,
        script_path="/tmp/site-ai.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        rate_limiter=SimpleNamespace(),
        capture_record_writer=lambda _request: None,  # type: ignore[arg-type]
    )
    script = RecordProducingScript()

    with bind_runtime(runtime):
        first = script.capture_url(3, fresh_state.url)
        second = script.capture_url(3, fresh_state.url)

    assert first == second == {"capture_action": "fresh"}
    assert fetches == [fresh_state.url, fresh_state.url]


def test_record_writer_preserves_recent_failure_backoff() -> None:
    now = datetime.now(UTC)
    failed_state = UrlState(
        url="https://example.com/page",
        url_id=1,
        last_attempted_at=now,
        last_capture_id=8,
        last_error_kind="timeout",
        consecutive_failures=2,
    )

    class RecordProducingScript(ScriptBase):
        def url_state(self, url: str) -> UrlState:
            assert url == failed_state.url
            return failed_state

        def standard_capture(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("backoff must precede transport")

    runtime = ScriptRuntime(
        db=object(),  # type: ignore[arg-type]
        script_id=3,
        script_path="/tmp/site-ai.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        rate_limiter=SimpleNamespace(),
        capture_record_writer=lambda _request: None,  # type: ignore[arg-type]
    )

    with bind_runtime(runtime), pytest.raises(
        CaptureDeferred,
        match="recent_failure_backoff",
    ):
        RecordProducingScript().capture_url(3, failed_state.url)


def test_default_resource_render_preserves_raw_binary_bytes(monkeypatch) -> None:
    engine, db = _db()
    body = b"\x89PNG\r\nexact-bytes"
    try:
        db.add(CrawlerScript(id=5, script_path="/tmp/script.py"))
        db.add(ArtifactFile(id=1, written_bytes=len(body)))
        db.flush()
        artifact = Artifact(
            file_id=1,
            offset=0,
            size_bytes=len(body),
            content_hash="a" * 32,
        )
        db.add(artifact)
        url = get_or_create_url(db, "https://example.com/image.png")
        db.flush()
        db.add(
            GetCapture(
                url_id=url.id,
                script_id=5,
                artifact_id=artifact.id,
                content_type_code=content_type_codes.get_or_create(db, "image/png"),
            )
        )
        db.commit()
        monkeypatch.setattr(
            "webarchiver.storage.factory.build_artifact_storage",
            lambda: SimpleNamespace(get_bytes=lambda _path: body),
        )

        result = ScriptBase().render_resource("https://example.com/image.png", db=db)

        assert result.body == body
        assert result.content_type == "image/png"
        assert result.mode == "raw"
    finally:
        db.close()
        engine.dispose()
