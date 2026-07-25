from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import xxhash
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    GetCapture,
    SiteAiRecordView,
)
from webarchiver.db.session import (
    bind_trial_schema,
    current_trial_schema,
    reset_trial_schema,
)
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.replay.urlkey_index import (
    ReplayCaptureIdentityMismatchError,
    ReplayUrlkeyIndexPersistenceError,
)
from webarchiver.script_runtime.binding import (
    CaptureRecordWriteRequest,
    CaptureRecordWriteReceipt,
    ScriptRecordPersistenceError,
    record_persistence_identity,
    verify_artifact_persistence_identities,
)
from webarchiver.site_ai.errors import SiteAiPlatformPersistenceError
from webarchiver.site_ai.records import (
    PRODUCTION_STAGE,
    STAGING_STAGE,
    RecordViewPersistenceError,
)
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.storage import factory as storage_factory
from webarchiver.storage.factory import (
    build_artifact_storage,
    remove_trial_artifact_storage,
    trial_artifact_storage_root,
)
from webarchiver.storage.shared import ArtifactReuseIntegrityError, store_artifact


class _FakeDb:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def execute(self, statement, params=None):
        _ = params
        self.executed.append(str(statement))


def _artifact_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    ArtifactFile.__table__.create(engine)
    Artifact.__table__.create(engine)
    return engine, sessionmaker(bind=engine, future=True)()


def _settings(root: Path):
    return SimpleNamespace(
        local_artifact_root=str(root),
        local_artifact_packfile_max_bytes=4096,
    )


def _run_capture_record_writer(
    kwargs: dict[str, object],
    result: ScriptExecutionResult,
    *,
    stored_artifact_ids: tuple[int, ...] = (),
) -> CaptureRecordWriteReceipt:
    writer = kwargs["capture_record_writer"]
    assert callable(writer)
    payload = dict(result.result or {})
    record_view = payload.pop("record_view", None)
    payload.pop("saved_records", None)
    receipt = writer(
        CaptureRecordWriteRequest(
            capture_kind=str(result.capture_kind),
            capture_id=int(result.capture_id),
            evidence=payload,
            record_view=dict(record_view) if isinstance(record_view, dict) else None,
            stored_artifact_ids=stored_artifact_ids,
        )
    )
    assert isinstance(receipt, CaptureRecordWriteReceipt)
    result.result = dict(receipt.evidence)
    result.saved_record_count = receipt.saved_record_count
    return receipt


def _site_ai_record_row(
    row_id: int,
    record: dict[str, object],
    *,
    stage: str,
    staging_run_id: str = "",
) -> SiteAiRecordView:
    now = datetime(2026, 7, 21, 12, 34, 56, tzinfo=UTC)
    return SiteAiRecordView(
        id=row_id,
        apex_domain_id=2,
        site_package_id=11,
        script_id=7,
        source_url=str(record.get("source_url") or "https://example.com/a"),
        record_key=f"article:{row_id}",
        record_type="article",
        stage=stage,
        staging_run_id=staging_run_id,
        record_json=dict(record),
        artifact_refs_json=(
            dict(record["artifact_refs"])
            if isinstance(record.get("artifact_refs"), dict)
            else None
        ),
        is_deleted=False,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )


def test_trial_record_identity_rejects_content_change_before_public_settlement(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    row = _site_ai_record_row(
        101,
        {"source_url": "https://example.com/a", "title": "original"},
        stage=STAGING_STAGE,
        staging_run_id="staging-run",
    )
    identity = record_persistence_identity(row)
    row.record_json["title"] = "changed"

    trial_db = MagicMock()
    filtered_query = trial_db.query.return_value.filter.return_value
    filtered_query.populate_existing.return_value.all.return_value = [row]

    @contextmanager
    def execution_context(_db, schema):
        assert schema == "trial_pkg_11_run_13"
        yield trial_db

    monkeypatch.setattr(
        execution_module,
        "RoutePackageTrialStaging",
        lambda: SimpleNamespace(execution_context=execution_context),
    )

    with pytest.raises(
        ScriptRecordPersistenceError,
        match="changed before public settlement",
    ):
        execution_module._load_trial_records(
            MagicMock(),
            schema="trial_pkg_11_run_13",
            identities=(identity,),
        )


def test_trial_put_get_isolated_from_same_production_packfile_id_and_context_restores(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "artifacts"
    monkeypatch.setattr(storage_factory, "get_settings", lambda: _settings(root))
    production_engine, production_db = _artifact_session()
    trial_engine, trial_db = _artifact_session()
    try:
        production_storage = build_artifact_storage()
        production = production_storage.put_bytes(b"prod!", db=production_db)
        production_db.commit()

        token = bind_trial_schema("trial_pkg_12_run_34")
        try:
            trial_storage = build_artifact_storage()
            trial = trial_storage.put_bytes(b"trial", db=trial_db)
            trial_db.commit()

            assert trial.storage_key == production.storage_key
            assert trial_storage.root == root / "trials" / "trial_pkg_12_run_34"
            assert trial_storage.get_bytes(trial.storage_key) == b"trial"
            assert production_storage.get_bytes(production.storage_key) == b"prod!"
        finally:
            reset_trial_schema(token)

        restored_storage = build_artifact_storage()
        assert current_trial_schema() is None
        assert restored_storage.root == root
        assert restored_storage.get_bytes(production.storage_key) == b"prod!"
    finally:
        production_db.close()
        trial_db.close()
        production_engine.dispose()
        trial_engine.dispose()


def test_trial_artifact_root_rejects_schema_path_escape(tmp_path) -> None:
    root = tmp_path / "artifacts"
    production = root / "packfiles" / "00000000000000000001.pack"
    production.parent.mkdir(parents=True)
    production.write_bytes(b"production")

    with pytest.raises(ValueError, match="Unsafe SQL identifier"):
        trial_artifact_storage_root(root, "../packfiles")

    with pytest.raises(ValueError, match="Unsafe SQL identifier"):
        remove_trial_artifact_storage("../packfiles", base_root=root)

    assert production.read_bytes() == b"production"


def test_trial_artifact_root_rejects_symlinked_trials_directory(tmp_path) -> None:
    root = tmp_path / "artifacts"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "trials").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="cannot be a symlink"):
        trial_artifact_storage_root(root, "trial_pkg_12_run_34")

    assert list(outside.iterdir()) == []


def test_drop_schema_removes_only_matching_trial_artifacts(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "artifacts"
    production = root / "packfiles" / "00000000000000000001.pack"
    trial = root / "trials" / "trial_pkg_12_run_34" / "packfiles" / "00000000000000000001.pack"
    other_trial = root / "trials" / "trial_pkg_12_run_35" / "packfiles" / "00000000000000000001.pack"
    production.parent.mkdir(parents=True)
    trial.parent.mkdir(parents=True)
    other_trial.parent.mkdir(parents=True)
    production.write_bytes(b"production")
    trial.write_bytes(b"trial")
    other_trial.write_bytes(b"other")
    monkeypatch.setattr(storage_factory, "get_settings", lambda: _settings(root))

    db = _FakeDb()
    RoutePackageTrialStaging().drop_schema(db, "trial_pkg_12_run_34")

    assert db.executed == ["DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE"]
    assert production.read_bytes() == b"production"
    assert not (root / "trials" / "trial_pkg_12_run_34").exists()
    assert other_trial.read_bytes() == b"other"


def test_trial_capture_orchestrator_uses_requests_once_without_session_tables() -> None:
    from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    request = SimpleNamespace(
        method="post",
        url="https://example.com/submit",
        request_body=b"a=1",
        request_content_type="application/x-www-form-urlencoded",
    )
    expected = object()
    calls: list[object] = []

    def requests_transport(value):
        calls.append(value)
        return expected

    token = bind_trial_schema("trial_pkg_12_run_34")
    try:
        with sessionmaker(bind=engine, future=True)() as db:
            result = CaptureOrchestrator(
                settings=SimpleNamespace(escalation_enabled=True),
            ).capture(request, requests_transport=requests_transport, db=db)
    finally:
        reset_trial_schema(token)
        engine.dispose()

    assert result is expected
    assert calls == [request]


def test_trial_schema_prepare_uses_independent_committed_management_session() -> None:
    caller = _FakeDb()
    events: list[object] = []

    class Transaction:
        def __enter__(self):
            events.append("begin")
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            events.append("commit" if exc_type is None else "rollback")

    class ManagementDb(_FakeDb):
        def __enter__(self):
            events.append("open")
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            events.append("close")

        def begin(self):
            return Transaction()

    management = ManagementDb()
    staging = RoutePackageTrialStaging(
        management_session_factory=lambda db: events.append(("factory", db)) or management,
    )
    staging.create_trial_schema = (
        lambda db, schema: events.append(("create", db, schema))
    )

    staging.prepare_trial_schema(caller, "trial_pkg_12_run_34")

    assert caller.executed == []
    assert events == [
        ("factory", caller),
        "open",
        "begin",
        ("create", management, "trial_pkg_12_run_34"),
        "commit",
        "close",
    ]


def test_explicit_gc_drop_commits_independently_before_cleanup(
    monkeypatch,
) -> None:
    caller = _FakeDb()
    events: list[object] = []

    class Transaction:
        def __enter__(self):
            events.append("begin")
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            events.append("commit" if exc_type is None else "rollback")

    class ManagementDb(_FakeDb):
        def __enter__(self):
            events.append("open")
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            events.append("close")

        def begin(self):
            return Transaction()

        def execute(self, statement, params=None):
            super().execute(statement, params)
            events.append(("drop", str(statement)))

    management = ManagementDb()
    monkeypatch.setattr(
        "webarchiver.route_packages.trial_staging.remove_trial_artifact_storage",
        lambda schema: events.append(("cleanup", schema)),
    )
    staging = RoutePackageTrialStaging(
        management_session_factory=lambda _db: management,
    )

    staging.drop_schema(caller, "trial_pkg_12_run_34")

    assert caller.executed == []
    assert events == [
        "open",
        "begin",
        ("drop", "DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE"),
        "commit",
        "close",
        ("cleanup", "trial_pkg_12_run_34"),
    ]


def test_transactional_drop_cleans_artifacts_only_after_outer_commit(monkeypatch) -> None:
    cleaned: list[str] = []
    executed: list[str] = []
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with Session(engine) as db:
            db.execute(text("SELECT 1"))
            monkeypatch.setattr(db, "execute", lambda statement, params=None: executed.append(str(statement)))
            monkeypatch.setattr(
                "webarchiver.route_packages.trial_staging.remove_trial_artifact_storage",
                cleaned.append,
            )

            RoutePackageTrialStaging().drop_schema_transactionally(
                db,
                "trial_pkg_12_run_34",
            )

            assert cleaned == []
            db.commit()
            assert cleaned == ["trial_pkg_12_run_34"]
    finally:
        engine.dispose()

    assert executed == ["DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE"]


def test_transactional_drop_rollback_preserves_trial_artifacts(monkeypatch) -> None:
    cleaned: list[str] = []
    executed: list[str] = []
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with Session(engine) as db:
            db.execute(text("SELECT 1"))
            monkeypatch.setattr(db, "execute", lambda statement, params=None: executed.append(str(statement)))
            monkeypatch.setattr(
                "webarchiver.route_packages.trial_staging.remove_trial_artifact_storage",
                cleaned.append,
            )

            RoutePackageTrialStaging().drop_schema_transactionally(
                db,
                "trial_pkg_12_run_34",
            )
            db.rollback()
            db.commit()

            assert cleaned == []
    finally:
        engine.dispose()

    assert executed == ["DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE"]


def test_transactional_drop_savepoint_rollback_cannot_replay_cleanup(monkeypatch) -> None:
    cleaned: list[str] = []
    executed: list[str] = []
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with Session(engine) as db:
            db.execute(text("SELECT 1"))
            nested = db.begin_nested()
            monkeypatch.setattr(
                db,
                "execute",
                lambda statement, params=None: executed.append(str(statement)),
            )
            monkeypatch.setattr(
                "webarchiver.route_packages.trial_staging.remove_trial_artifact_storage",
                cleaned.append,
            )

            RoutePackageTrialStaging().drop_schema_transactionally(
                db,
                "trial_pkg_12_run_34",
            )
            nested.rollback()
            db.commit()

            assert cleaned == []
    finally:
        engine.dispose()

    assert executed == ["DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE"]


def test_failed_committed_drop_keeps_trial_artifacts(monkeypatch) -> None:
    caller = _FakeDb()
    cleaned: list[str] = []

    class Transaction:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return None

    class ManagementDb:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return None

        def begin(self):
            return Transaction()

        def execute(self, statement, params=None):
            _ = statement, params
            raise RuntimeError("drop failed")

    monkeypatch.setattr(
        "webarchiver.route_packages.trial_staging.remove_trial_artifact_storage",
        cleaned.append,
    )
    staging = RoutePackageTrialStaging(
        management_session_factory=lambda _db: ManagementDb(),
    )

    with pytest.raises(RuntimeError, match="drop failed"):
        staging.drop_schema(caller, "trial_pkg_12_run_34")

    assert cleaned == []


def test_site_ai_trial_context_uses_postgres_schema_staging(monkeypatch) -> None:
    from webarchiver.site_ai import execution as execution_module

    expected_context = object()
    calls: list[tuple[object, ...]] = []

    class Staging:
        def schema_name(self, package_id, trial_run_id):
            calls.append(("schema_name", package_id, trial_run_id))
            return "trial_pkg_11_run_13"

        def prepare_trial_schema(self, db, schema):
            calls.append(("prepare_trial_schema", db, schema))

        def execution_context(self, db, schema):
            calls.append(("execution_context", db, schema))
            return expected_context

    db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(execution_module, "RoutePackageTrialStaging", Staging)

    context = service.trial_context(
        db,
        package=SimpleNamespace(id=11),
        trial=SimpleNamespace(id=13),
    )

    assert context is expected_context
    assert calls == [
        ("schema_name", 11, 13),
        ("prepare_trial_schema", db, "trial_pkg_11_run_13"),
        ("execution_context", db, "trial_pkg_11_run_13"),
    ]


def test_staging_record_is_written_and_rendered_in_trial_before_identity_handoff(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    schema = "trial_pkg_11_run_13"
    events: list[tuple[str, str | None]] = []
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=5,
        package_path="/tmp/pkg",
        staging_run_id="staging-run",
        status="staging",
    )
    trial = SimpleNamespace(
        id=13,
        site_package_id=11,
        apex_domain_id=2,
        script_id=5,
        staging_run_id="staging-run",
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    contract = SimpleNamespace(
        record_identity=SimpleNamespace(url_to_record_cardinality="one"),
    )
    trial_row: SiteAiRecordView | None = None

    @contextmanager
    def trial_context():
        token = bind_trial_schema(schema)
        try:
            yield
        finally:
            reset_trial_schema(token)

    def execute_with_script(*args, **kwargs):
        _ = args
        events.append(("capture", current_trial_schema()))
        result = ScriptExecutionResult(
            script_path=script.script_path,
            capture_id=1,
            capture_kind="get",
            script_id=script.id,
            result={"record_view": {"source_url": "https://example.com/a", "title": "A"}},
        )
        receipt = _run_capture_record_writer(kwargs, result)
        assert receipt.saved_record_count is None
        assert tuple(identity.row_id for identity in receipt.record_identities) == (101,)
        return result

    def assert_codec_capture(*args, **kwargs):
        _ = args, kwargs
        events.append(("capture_validation", current_trial_schema()))
        return None

    def store_record_views(*args, **kwargs):
        nonlocal trial_row
        _ = args
        events.append(("record_view_write", current_trial_schema()))
        record = dict(kwargs["records"][0])
        if current_trial_schema() is not None:
            trial_row = _site_ai_record_row(
                101,
                record,
                stage=STAGING_STAGE,
                staging_run_id="staging-run",
            )
            return [trial_row]
        return [
            _site_ai_record_row(
                201,
                record,
                stage=STAGING_STAGE,
                staging_run_id="staging-run",
            )
        ]

    def verify_record_identities(_db, identities):
        events.append(("record_proof", current_trial_schema()))
        assert len(identities) == 1

    def load_trial_records(_db, *, schema: str, identities):
        events.append(("trial_record_load", current_trial_schema()))
        assert schema == "trial_pkg_11_run_13"
        assert len(identities) == 1
        assert identities[0].row_id == 101
        assert trial_row is not None
        return [dict(trial_row.record_json)]

    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=execute_with_script,
        artifact_storage_factory=lambda: object(),
    )
    service.route_package_script = lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
        route_name="0",
        script=script,
    )
    service.trial_context = lambda *_args, **_kwargs: trial_context()

    current_trial_run = MagicMock(return_value=trial)
    monkeypatch.setattr(execution_module, "current_trial_run", current_trial_run)
    monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: contract)
    monkeypatch.setattr(execution_module.execution_assertions, "assert_codec_capture", assert_codec_capture)
    monkeypatch.setattr(execution_module, "assert_artifact_refs", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        execution_module,
        "render_site_package_url",
        lambda *_args, **_kwargs: events.append(("render_validation", current_trial_schema()))
        or object(),
    )
    monkeypatch.setattr(execution_module, "assert_render_contains_record", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(execution_module, "store_record_views", store_record_views)
    monkeypatch.setattr(
        execution_module,
        "verify_record_persistence_identities",
        verify_record_identities,
    )
    monkeypatch.setattr(execution_module, "_load_trial_records", load_trial_records)
    monkeypatch.setattr(
        execution_module,
        "record_trial_success",
        lambda *_args, **_kwargs: events.append(("trial_governance", current_trial_schema())),
    )

    db = SimpleNamespace(
        commit=lambda: events.append(("commit", current_trial_schema())),
    )
    result = service.execute_package(
        db,
        url="https://example.com/a",
        package=package,
        stage=STAGING_STAGE,
    )

    assert result.trial_run_id == trial.id
    assert events == [
        ("capture", schema),
        ("capture_validation", schema),
        ("record_view_write", schema),
        ("render_validation", schema),
        ("record_proof", schema),
        ("trial_governance", None),
        ("trial_record_load", None),
        ("record_view_write", None),
        ("render_validation", None),
        ("record_proof", None),
        ("commit", None),
    ]


def test_staging_worker_execution_fails_closed_before_crossing_process_boundary(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id="staging-run",
        status="staging",
    )
    trial = SimpleNamespace(id=13, script_id=None, executed_url_count=0)
    calls: list[str] = []
    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=lambda *_args, **_kwargs: calls.append("execute"),
    )
    current_trial_run = MagicMock(return_value=trial)
    monkeypatch.setattr(execution_module, "current_trial_run", current_trial_run)
    monkeypatch.setattr(
        execution_module,
        "record_trial_failure",
        lambda *_args, **_kwargs: calls.append("failure"),
    )

    with pytest.raises(
        SiteAiPlatformPersistenceError,
        match="cannot cross the worker process boundary",
    ):
        service.execute_package(
            SimpleNamespace(),
            url="https://example.com/a",
            package=package,
            stage=STAGING_STAGE,
            use_worker=True,
        )

    current_trial_run.assert_not_called()
    assert calls == []


def test_production_worker_execution_fails_closed_without_freezing_package(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id=None,
        status="approved",
    )
    calls: list[str] = []
    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: calls.append("load"),
        execute_with_script=lambda *_args, **_kwargs: calls.append("execute"),
    )
    monkeypatch.setattr(
        execution_module,
        "freeze_package_for_failure",
        lambda *_args, **_kwargs: calls.append("freeze"),
    )

    with pytest.raises(
        SiteAiPlatformPersistenceError,
        match="cannot cross the worker process boundary",
    ):
        service.execute_package(
            SimpleNamespace(),
            url="https://example.com/a",
            package=package,
            stage=PRODUCTION_STAGE,
            use_worker=True,
        )

    assert calls == []


def test_production_result_and_success_governance_commit_atomically(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    events: list[str] = []
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id=None,
        status="approved",
        review_checkpoint_json={},
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    execution_result = ScriptExecutionResult(
        script_path=script.script_path,
        capture_id=41,
        capture_kind="get",
        script_id=script.id,
        result={
            "capture_kind": "post",
            "capture_id": 999,
            "artifact_id": 8,
            "status": "stored",
            "html": "<html>whole page</html>",
            "raw_bytes": b"whole page",
            "dom": {"whole": "tree"},
            "record_view": {"source_url": "https://example.com/a", "body": "secret"},
            "saved_records": [{"source_url": "https://example.com/a", "body": "secret"}],
            "saved_information_summary": {
                "saved_record_count": 999,
                "saved_tables": ["site_ai_packages"],
            },
            "_site_ai_assert_html": "internal",
            "site_ai": {"package_id": 999, "stage": "staging", "record_view": {"body": "secret"}},
        },
    )

    def execute_with_script(*_args, **kwargs):
        events.append("execute")
        receipt = _run_capture_record_writer(kwargs, execution_result)
        assert receipt.record_count == 1
        assert receipt.saved_record_count == len(receipt.record_identities) == 1
        db.commit()
        return execution_result

    def validate(*_args, **_kwargs):
        events.append("validate")
        return ([{"source_url": "https://example.com/a", "body": "secret"}], True, ())

    def persist_records(*_args, **_kwargs):
        events.append("persist_records")
        return [
            record_persistence_identity(
                _site_ai_record_row(
                    301,
                    {"source_url": "https://example.com/a", "body": "secret"},
                    stage=PRODUCTION_STAGE,
                )
            )
        ]

    db = SimpleNamespace(
        commit=lambda: events.append("commit"),
        rollback=lambda: events.append("rollback"),
    )
    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=execute_with_script,
    )
    service.route_package_script = (
        lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
    )
    monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(execution_module, "_validated_site_ai_records", validate)
    monkeypatch.setattr(
        execution_module,
        "_persist_site_ai_records",
        persist_records,
    )
    monkeypatch.setattr(
        execution_module,
        "record_production_success",
        lambda *_args, **_kwargs: events.append("package_success"),
    )

    returned = service.execute_package(
        db,
        url="https://example.com/a",
        package=package,
        stage=PRODUCTION_STAGE,
    )

    assert returned is execution_result
    assert returned.saved_record_count == 1
    assert returned.result == {
        "capture_kind": "get",
        "capture_id": 41,
        "artifact_id": 8,
        "status": "stored",
        "site_ai": {
            "package_id": package.id,
            "stage": PRODUCTION_STAGE,
            "status": "approved",
            "record_view_count": 1,
        },
        "saved_information_summary": {
            "capture_result_status": "stored",
            "saved_record_count": 1,
        },
    }
    assert events == [
        "execute",
        "validate",
        "package_success",
        "persist_records",
        "commit",
    ]


def test_success_commit_failure_rolls_back_without_freezing_package(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    events: list[str] = []
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id=None,
        status="approved",
        review_checkpoint_json={},
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    execution_result = ScriptExecutionResult(
        script_path=script.script_path,
        capture_id=41,
        capture_kind="get",
        script_id=script.id,
        result={"status": "stored"},
    )

    def fail_commit() -> None:
        events.append("commit")
        raise RuntimeError("commit failed")

    db = SimpleNamespace(
        commit=fail_commit,
        rollback=lambda: events.append("rollback"),
    )

    def persist_records(*_args, **_kwargs):
        events.append("persist_records")
        return []

    def execute_with_script(*_args, **kwargs):
        receipt = _run_capture_record_writer(kwargs, execution_result)
        assert receipt.saved_record_count == 0
        assert receipt.record_identities == ()
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            raise ReplayUrlkeyIndexPersistenceError(
                "script capture transaction failed"
            ) from exc
        return execution_result

    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=execute_with_script,
    )
    service.route_package_script = (
        lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
    )
    monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        execution_module,
        "_validated_site_ai_records",
        lambda *_args, **_kwargs: ([], False, ()),
    )
    monkeypatch.setattr(
        execution_module,
        "_persist_site_ai_records",
        persist_records,
    )
    monkeypatch.setattr(
        execution_module,
        "record_production_success",
        lambda *_args, **_kwargs: events.append("package_success"),
    )
    monkeypatch.setattr(
        execution_module,
        "freeze_package_for_failure",
        lambda *_args, **_kwargs: events.append("freeze"),
    )

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="script capture transaction failed",
    ):
        service.execute_package(
            db,
            url="https://example.com/a",
            package=package,
            stage=PRODUCTION_STAGE,
        )

    assert events == [
        "package_success",
        "persist_records",
        "commit",
        "rollback",
        "rollback",
    ]


@pytest.mark.parametrize(
    "failure",
    [
        SQLAlchemyError("database write failed"),
        OSError("artifact fsync failed"),
        ArtifactReuseIntegrityError("artifact identity mismatch"),
        ReplayCaptureIdentityMismatchError("replay identity mismatch"),
        RecordViewPersistenceError("record returning mismatch"),
        SiteAiAssertionError(
            "trusted capture disappeared",
            failure_kind="record_assert_fail",
            evidence={"status": "record_capture_missing"},
        ),
    ],
    ids=[
        "sqlalchemy",
        "oserror",
        "artifact-integrity",
        "replay-consistency",
        "record-persistence",
        "trusted-capture-missing",
    ],
)
def test_production_platform_failure_rolls_back_without_freezing_package(
    monkeypatch,
    failure: Exception,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    events: list[str] = []
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id=None,
        status="approved",
        review_checkpoint_json={},
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    execution_result = ScriptExecutionResult(
        script_path=script.script_path,
        capture_id=41,
        capture_kind="get",
        script_id=script.id,
        result={"record_view": {"source_url": "https://example.com/a"}},
    )

    def execute_with_script(*_args, **kwargs):
        _run_capture_record_writer(kwargs, execution_result)
        return execution_result

    def fail_validation(*_args, **_kwargs):
        raise failure

    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=execute_with_script,
    )
    service.route_package_script = (
        lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
    )
    monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(execution_module, "_validated_site_ai_records", fail_validation)
    monkeypatch.setattr(
        execution_module,
        "freeze_package_for_failure",
        lambda *_args, **_kwargs: events.append("freeze"),
    )
    db = SimpleNamespace(
        rollback=lambda: events.append("rollback"),
        commit=lambda: events.append("commit"),
    )

    with pytest.raises(type(failure), match=str(failure)):
        service.execute_package(
            db,
            url="https://example.com/a",
            package=package,
            stage=PRODUCTION_STAGE,
        )

    assert events == ["rollback"]


def test_production_package_assertion_rolls_back_then_freezes_in_clean_transaction(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    events: list[str] = []
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id=None,
        status="approved",
        review_checkpoint_json={},
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    execution_result = ScriptExecutionResult(
        script_path=script.script_path,
        capture_id=41,
        capture_kind="get",
        script_id=script.id,
        result={},
    )
    failure = SiteAiAssertionError(
        "codec drifted",
        failure_kind="structure_assert_fail",
        evidence={"status": "drift"},
    )

    def execute_with_script(*_args, **kwargs):
        _run_capture_record_writer(kwargs, execution_result)
        return execution_result

    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=execute_with_script,
    )
    service.route_package_script = (
        lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
    )
    monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        execution_module,
        "_validated_site_ai_records",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
    )
    monkeypatch.setattr(
        execution_module,
        "freeze_package_for_failure",
        lambda *_args, **_kwargs: events.append("freeze"),
    )
    db = SimpleNamespace(
        rollback=lambda: events.append("rollback"),
        commit=lambda: events.append("commit"),
    )

    with pytest.raises(SiteAiAssertionError, match="codec drifted"):
        service.execute_package(
            db,
            url="https://example.com/a",
            package=package,
            stage=PRODUCTION_STAGE,
        )

    assert events == ["rollback", "freeze", "commit"]


def test_trial_platform_failure_is_not_converted_to_trial_execution_error(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    events: list[str] = []
    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id="run-1",
        status="staging",
    )
    trial = SimpleNamespace(
        id=13,
        site_package_id=11,
        apex_domain_id=2,
        script_id=7,
        staging_run_id="run-1",
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    execution_result = ScriptExecutionResult(
        script_path=script.script_path,
        capture_id=41,
        capture_kind="get",
        script_id=script.id,
        result={},
    )

    def execute_with_script(*_args, **kwargs):
        _run_capture_record_writer(kwargs, execution_result)
        return execution_result

    service = execution_module.SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=execute_with_script,
    )
    service.route_package_script = (
        lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
    )
    service.trial_context = lambda *_args, **_kwargs: nullcontext()
    monkeypatch.setattr(execution_module, "current_trial_run", lambda *_args, **_kwargs: trial)
    monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        execution_module,
        "_validated_site_ai_records",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("trial artifact read failed")
        ),
    )
    monkeypatch.setattr(
        execution_module,
        "record_trial_failure",
        lambda *_args, **_kwargs: events.append("trial-failure"),
    )
    db = SimpleNamespace(
        rollback=lambda: events.append("rollback"),
        commit=lambda: events.append("commit"),
    )

    with pytest.raises(OSError, match="trial artifact read failed"):
        service.execute_package(
            db,
            url="https://example.com/a",
            package=package,
            stage=STAGING_STAGE,
        )

    assert events == ["rollback"]


def test_isolated_trial_commits_before_public_artifact_promotion_and_record_write(
    tmp_path,
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    root = tmp_path / "artifacts"
    monkeypatch.setattr(storage_factory, "get_settings", lambda: _settings(root))
    public_engine, public_db = _artifact_session()
    trial_engine, trial_db = _artifact_session()
    schema = "trial_pkg_11_run_13"
    try:
        production_artifact = store_artifact(public_db, b"production", None)
        public_db.commit()
        cached_production = public_db.get(Artifact, production_artifact.id)
        assert cached_production is production_artifact

        SiteAiRecordView.__table__.create(public_engine)
        GetCapture.__table__.create(trial_engine)
        SiteAiRecordView.__table__.create(trial_engine)
        captured_at = datetime(2026, 7, 21, 12, 34, 56, tzinfo=UTC)

        package = SimpleNamespace(
            id=11,
            apex_domain_id=2,
            script_id=7,
            package_path="/tmp/pkg",
            staging_run_id="staging-run",
            status="staging",
        )
        trial = SimpleNamespace(
            id=13,
            site_package_id=11,
            apex_domain_id=2,
            script_id=7,
            staging_run_id="staging-run",
        )
        script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
        contract = SimpleNamespace(
            record_identity=SimpleNamespace(url_to_record_cardinality="one"),
            runtime_asserts=SimpleNamespace(artifact_refs_must_exist=True),
            resolve_record=lambda record: (SimpleNamespace(), record),
        )
        persisted_records: list[dict[str, object]] = []
        trial_values: dict[str, object] = {}

        def execute_with_script(execution_db, **kwargs):
            assert execution_db is trial_db
            trial_raw_artifact = store_artifact(
                trial_db,
                b"<html><body>raw capture</body></html>",
                "text/html",
            )
            trial_derived_artifact = store_artifact(
                trial_db,
                b'{"profile":"site-ai-useful-artifact-v1"}',
                "application/json",
            )
            trial_nested_artifact = store_artifact(
                trial_db,
                b"nested trial artifact",
                "application/octet-stream",
            )
            trial_db.add(
                GetCapture(
                    id=41,
                    url_id=1,
                    script_id=7,
                    artifact_id=trial_raw_artifact.id,
                    artifact_processor_script_id=0,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                    started_at=captured_at,
                    finished_at=captured_at,
                )
            )
            trial_db.flush()
            trial_raw_id = int(trial_raw_artifact.id)
            trial_derived_id = int(trial_derived_artifact.id)
            trial_nested_id = int(trial_nested_artifact.id)
            trial_derived_path = trial_derived_artifact.storage_path
            trial_nested_path = trial_nested_artifact.storage_path
            trial_values.update(
                raw_id=trial_raw_id,
                derived_id=trial_derived_id,
                nested_id=trial_nested_id,
                derived_path=trial_derived_path,
            )
            result = ScriptExecutionResult(
                script_path=script.script_path,
                capture_id=41,
                capture_kind="get",
                script_id=script.id,
                is_trial=True,
                trial_run_id=trial.id,
                result={
                    "artifact_id": trial_raw_id,
                    "response_artifact_id": trial_raw_id,
                    "capture_id": 41,
                    "request_body_id": 19,
                    "record_view": {
                        "source_url": "https://example.com/a",
                        "title": "A",
                        "body": f"literal {trial_derived_path}",
                        "artifact_id": trial_derived_id,
                        "capture_id": 41,
                        "request_body_id": 19,
                        "artifact_refs": {
                            "useful_payload": {
                                "artifact_id": trial_derived_id,
                                "kind": "site_ai_useful_artifact",
                                "script_id": 7,
                                "nested_ref": {
                                    "artifact_id": trial_nested_id,
                                },
                            },
                            "by_id": trial_derived_id,
                            "by_path": trial_derived_path,
                            "metadata": {
                                "artifact_id": trial_derived_id,
                                "script_id": 999,
                            },
                            "nested": {
                                "wrapper": [
                                    {
                                        "artifact_id": trial_nested_id,
                                        "label": "preserved metadata",
                                    },
                                    [trial_nested_path],
                                ]
                            },
                        },
                    },
                },
            )
            receipt = _run_capture_record_writer(
                kwargs,
                result,
                stored_artifact_ids=(
                    trial_raw_id,
                    trial_derived_id,
                    trial_nested_id,
                ),
            )
            assert receipt.saved_record_count is None
            assert len(receipt.record_identities) == 1
            return result

        service = execution_module.SiteAiExecutionService(
            load_script_module_fn=lambda _path: None,
            execute_with_script=execute_with_script,
            artifact_storage_factory=build_artifact_storage,
        )
        service.route_package_script = lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
        trial_staging = RoutePackageTrialStaging(
            trial_session_factory=lambda _db: trial_db,
        )
        service.trial_context = lambda *_args, **_kwargs: (
            trial_staging.execution_context(public_db, schema)
        )
        monkeypatch.setattr(
            execution_module,
            "RoutePackageTrialStaging",
            lambda: trial_staging,
        )

        monkeypatch.setattr(execution_module, "current_trial_run", lambda *_args, **_kwargs: trial)
        monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: contract)
        monkeypatch.setattr(
            execution_module.execution_assertions,
            "assert_codec_capture",
            lambda *_args, **_kwargs: None,
        )
        def store_record_views(store_db, **kwargs):
            record = dict(kwargs["records"][0])
            if current_trial_schema() is not None:
                row = _site_ai_record_row(
                    401,
                    record,
                    stage=STAGING_STAGE,
                    staging_run_id="staging-run",
                )
                store_db.add(row)
                store_db.flush()
                return [row]
            persisted_records.append(record)
            row = _site_ai_record_row(
                501,
                record,
                stage=STAGING_STAGE,
                staging_run_id="staging-run",
            )
            store_db.add(row)
            store_db.flush()
            return [row]

        monkeypatch.setattr(
            execution_module,
            "store_record_views",
            store_record_views,
        )
        trial_record_handoffs: list[tuple[object, ...]] = []
        load_trial_records = execution_module._load_trial_records

        def record_trial_handoff(db, *, schema, identities):
            trial_record_handoffs.append(tuple(identities))
            return load_trial_records(db, schema=schema, identities=identities)

        monkeypatch.setattr(
            execution_module,
            "_load_trial_records",
            record_trial_handoff,
        )
        monkeypatch.setattr(execution_module, "render_site_package_url", lambda *_args, **_kwargs: object())
        monkeypatch.setattr(execution_module, "assert_render_contains_record", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(execution_module, "record_trial_success", lambda *_args, **_kwargs: None)

        commits: list[str] = []

        def count_public_commit(_connection) -> None:
            commits.append("public")

        def count_trial_commit(_connection) -> None:
            commits.append("trial")

        event.listen(public_engine, "commit", count_public_commit)
        event.listen(trial_engine, "commit", count_trial_commit)
        try:
            result = service.execute_package(
                public_db,
                url="https://example.com/a",
                package=package,
                stage=STAGING_STAGE,
            )
        finally:
            event.remove(public_engine, "commit", count_public_commit)
            event.remove(trial_engine, "commit", count_trial_commit)

        assert commits == ["trial", "trial", "public"]
        assert trial_values["raw_id"] == production_artifact.id == 1
        assert trial_values["derived_id"] == 2
        assert trial_values["nested_id"] == 3
        assert isinstance(result, TrialCapturedResult)
        assert result.package_id == package.id
        assert result.trial_run_id == trial.id
        assert len(trial_record_handoffs) == 1
        assert len(trial_record_handoffs[0]) == 1
        assert trial_record_handoffs[0][0].row_id == 401
        assert not hasattr(trial_record_handoffs[0][0], "record_json")
        assert len(persisted_records) == 1
        record = persisted_records[0]
        promoted_derived_id = record["artifact_refs"]["by_id"]
        promoted_raw_id = record["artifact_refs"]["source_capture"]["artifact_id"]
        promoted_nested_id = record["artifact_refs"]["nested"]["wrapper"][0][
            "artifact_id"
        ]
        assert isinstance(promoted_derived_id, int)
        assert isinstance(promoted_raw_id, int)
        assert promoted_derived_id != trial_values["derived_id"]
        assert promoted_raw_id != trial_values["raw_id"]
        assert promoted_raw_id != promoted_derived_id
        promoted_derived = public_db.get(Artifact, promoted_derived_id)
        promoted_raw = public_db.get(Artifact, promoted_raw_id)
        promoted_nested = public_db.get(Artifact, promoted_nested_id)
        assert promoted_derived is not None
        assert promoted_raw is not None
        assert promoted_nested is not None
        assert record["artifact_refs"]["by_path"] == promoted_derived.storage_path
        assert record["artifact_refs"]["useful_payload"] == {
            "artifact_id": promoted_derived_id,
            "kind": "site_ai_useful_artifact",
            "script_id": 7,
            "nested_ref": {
                "artifact_id": promoted_nested_id,
            },
        }
        assert record["artifact_refs"]["metadata"] == {
            "artifact_id": promoted_derived_id,
            "script_id": 999,
        }
        assert record["artifact_refs"]["nested"] == {
            "wrapper": [
                {
                    "artifact_id": promoted_nested_id,
                    "label": "preserved metadata",
                },
                [promoted_nested.storage_path],
            ]
        }
        assert record["artifact_refs"]["source_capture"] == {
            "artifact_id": promoted_raw_id,
            "capture_kind": "get",
            "content_type": "text/html",
            "kind": "site_ai_source_capture",
        }
        assert record["artifact_id"] == trial_values["derived_id"]
        assert record["capture_id"] == 41
        assert record["request_body_id"] == 19
        assert record["body"] == f"literal {trial_values['derived_path']}"
        assert record["crawl_time"] == captured_at.isoformat()
        assert "source_capture_id" not in record
        assert public_db.get(Artifact, production_artifact.id) is cached_production
        public_storage = build_artifact_storage()
        assert public_storage.get_bytes(cached_production.storage_path) == b"production"
        assert public_storage.get_bytes(promoted_raw.storage_path) == b"<html><body>raw capture</body></html>"
        assert public_storage.get_bytes(promoted_derived.storage_path) == b'{"profile":"site-ai-useful-artifact-v1"}'
        assert public_storage.get_bytes(promoted_nested.storage_path) == b"nested trial artifact"
    finally:
        public_db.close()
        trial_db.close()
        public_engine.dispose()
        trial_engine.dispose()


def test_trial_output_without_artifacts_still_drops_isolated_capture_identity() -> None:
    from webarchiver.site_ai import execution as execution_module

    records, payload, receipts = execution_module._promote_trial_output_to_public(
        object(),  # no database access is needed when there are no snapshots
        snapshots=(),
        records=[
            {
                "source_url": "https://example.com/a",
                "source_capture_id": 41,
                "title": "A",
            }
        ],
        payload={
            "capture_kind": "get",
            "capture_id": 41,
            "url_id": 9,
            "request_body_id": 7,
            "request_content_type_code": 3,
            "content_type": "text/html",
        },
    )

    assert records == [{"source_url": "https://example.com/a", "title": "A"}]
    assert payload == {"content_type": "text/html"}
    assert receipts == ()


def test_public_promotion_receipt_rejects_same_size_damage_before_commit(
    tmp_path,
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    root = tmp_path / "artifacts"
    monkeypatch.setattr(storage_factory, "get_settings", lambda: _settings(root))
    engine, db = _artifact_session()
    payload = b"promoted exact bytes"
    snapshot = execution_module.TrialArtifactSnapshot(
        artifact_id=71,
        storage_path=f"artifact-pack://99/0/{len(payload)}",
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
        storage=SimpleNamespace(get_bytes=lambda _key: payload),
    )
    try:
        records, _public_payload, receipts = (
            execution_module._promote_trial_output_to_public(
                db,
                snapshots=(snapshot,),
                records=[{"artifact_refs": {"artifact_id": 71}}],
                payload={},
            )
        )
        assert records[0]["artifact_refs"]["artifact_id"] == receipts[0].artifact_id
        packfile = Path(build_artifact_storage().list_keys()[0])
        packfile.write_bytes(b"x" * len(payload))

        with pytest.raises(ArtifactReuseIntegrityError, match="bytes changed"):
            verify_artifact_persistence_identities(db, receipts)
        db.rollback()
        assert db.query(Artifact).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_trial_artifact_reference_limit_precedes_database_and_storage_io() -> None:
    from webarchiver.site_ai import execution as execution_module

    db = MagicMock()
    storage_factory = MagicMock()
    records = [
        {
            "artifact_refs": {
                "nested": {"items": list(range(1, 258))},
            }
        }
    ]

    with pytest.raises(SiteAiAssertionError, match="too many artifacts"):
        execution_module._snapshot_trial_artifacts(
            db,
            records=records,
            artifact_storage_factory=storage_factory,
        )

    db.query.assert_not_called()
    storage_factory.assert_not_called()


def test_record_artifact_reference_preflight_precedes_capture_io(monkeypatch) -> None:
    from webarchiver.site_ai import execution as execution_module

    codec_assertion = MagicMock()
    monkeypatch.setattr(
        execution_module.execution_assertions,
        "assert_codec_capture",
        codec_assertion,
    )
    db = MagicMock()
    storage_factory = MagicMock()
    result = ScriptExecutionResult(
        script_path="/tmp/pkg/0.py",
        capture_id=1,
        capture_kind="get",
        script_id=7,
        result={
            "record_view": {
                "source_url": "https://example.com/a",
                "artifact_refs": {
                    str(index): {"artifact_id": index + 1}
                    for index in range(257)
                },
            }
        },
    )
    contract = SimpleNamespace(
        record_identity=SimpleNamespace(url_to_record_cardinality="one")
    )

    with pytest.raises(SiteAiAssertionError, match="distinct artifact references"):
        execution_module._validated_site_ai_records(
            db,
            url="https://example.com/a",
            package=SimpleNamespace(id=11),
            contract=contract,
            result=result,
            stage=STAGING_STAGE,
            script_id=7,
            script_path="/tmp/pkg/0.py",
            artifact_storage_factory=storage_factory,
        )

    codec_assertion.assert_not_called()
    db.query.assert_not_called()
    storage_factory.assert_not_called()


def test_scalar_artifact_refs_preflight_precedes_capture_io(monkeypatch) -> None:
    from webarchiver.site_ai import execution as execution_module

    codec_assertion = MagicMock()
    monkeypatch.setattr(
        execution_module.execution_assertions,
        "assert_codec_capture",
        codec_assertion,
    )
    db = MagicMock()
    storage_factory = MagicMock()
    result = ScriptExecutionResult(
        script_path="/tmp/pkg/0.py",
        capture_id=1,
        capture_kind="get",
        script_id=7,
        result={"record_view": {"artifact_refs": 7}},
    )

    with pytest.raises(
        SiteAiAssertionError,
        match="artifact_refs must be a list or object",
    ):
        execution_module._validated_site_ai_records(
            db,
            url="https://example.com/a",
            package=SimpleNamespace(id=11),
            contract=SimpleNamespace(
                record_identity=SimpleNamespace(
                    url_to_record_cardinality="one"
                )
            ),
            result=result,
            stage=STAGING_STAGE,
            script_id=7,
            script_path="/tmp/pkg/0.py",
            artifact_storage_factory=storage_factory,
        )

    codec_assertion.assert_not_called()
    db.query.assert_not_called()
    storage_factory.assert_not_called()


def test_trial_artifact_occurrence_limit_precedes_io() -> None:
    from webarchiver.site_ai import execution as execution_module

    db = MagicMock()
    storage_factory = MagicMock()

    with pytest.raises(SiteAiAssertionError, match="too many artifacts"):
        execution_module._snapshot_trial_artifacts(
            db,
            records=[{"artifact_refs": {"items": [1] * 16_385}}],
            artifact_storage_factory=storage_factory,
        )

    db.query.assert_not_called()
    storage_factory.assert_not_called()


def test_record_artifact_storage_failure_is_platform_integrity_error(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    identity = (7, None)
    artifact = SimpleNamespace(
        id=7,
        storage_path="artifact-pack://1/0/1",
        size_bytes=1,
        content_hash="0" * 32,
    )
    monkeypatch.setattr(
        execution_module.execution_assertions,
        "assert_codec_capture",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        execution_module,
        "_locked_artifact_reference_rows",
        lambda _db, identities: {identity: artifact}
        if identities == frozenset({identity})
        else {},
    )
    storage = MagicMock()
    storage.get_bytes.side_effect = OSError("storage offline")
    storage_factory = MagicMock(return_value=storage)
    result = ScriptExecutionResult(
        script_path="/tmp/pkg/0.py",
        capture_id=1,
        capture_kind="get",
        script_id=7,
        result={
            "record_view": {
                "source_url": "https://example.com/a",
                "artifact_refs": {"payload": {"artifact_id": 7}},
            }
        },
    )

    with pytest.raises(
        execution_module.SiteAiArtifactIntegrityError,
        match="bytes are unavailable",
    ):
        execution_module._validated_site_ai_records(
            MagicMock(),
            url="https://example.com/a",
            package=SimpleNamespace(id=11),
            contract=SimpleNamespace(
                record_identity=SimpleNamespace(url_to_record_cardinality="one")
            ),
            result=result,
            stage=STAGING_STAGE,
            script_id=7,
            script_path="/tmp/pkg/0.py",
            artifact_storage_factory=storage_factory,
            stored_artifact_ids=(7,),
        )

    storage_factory.assert_called_once_with()
    storage.get_bytes.assert_called_once_with(artifact.storage_path)


def test_platform_source_capture_missing_is_integrity_failure(monkeypatch) -> None:
    from webarchiver.site_ai import execution as execution_module

    monkeypatch.setattr(execution_module, "Session", object)
    monkeypatch.setattr(
        execution_module.execution_assertions,
        "assert_codec_capture",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        execution_module,
        "_trusted_capture_provenance",
        lambda *_args, **_kwargs: execution_module._TrustedCaptureProvenance(
            source_url="https://example.com/a",
            crawl_time="2026-07-25T00:00:00+00:00",
            artifact_id=777,
            capture_kind="get",
            content_type="text/html",
        ),
    )
    monkeypatch.setattr(
        execution_module,
        "_locked_artifact_reference_rows",
        lambda *_args, **_kwargs: {},
    )

    with pytest.raises(
        execution_module.SiteAiArtifactIntegrityError,
        match="primary Capture Artifact disappeared",
    ):
        execution_module._validated_site_ai_records(
            MagicMock(),
            url="https://example.com/a",
            package=SimpleNamespace(id=11),
            contract=SimpleNamespace(
                record_identity=SimpleNamespace(
                    url_to_record_cardinality="one"
                )
            ),
            result=ScriptExecutionResult(
                script_path="/tmp/pkg/0.py",
                capture_id=1,
                capture_kind="get",
                script_id=7,
                result={"record_view": {"title": "A"}},
            ),
            stage=STAGING_STAGE,
            script_id=7,
            script_path="/tmp/pkg/0.py",
            artifact_storage_factory=MagicMock(),
        )


def test_isolated_trial_reuses_final_artifact_batch(monkeypatch) -> None:
    from webarchiver.site_ai import execution as execution_module

    payload = b"a"
    identity = (7, None)
    artifact = SimpleNamespace(
        id=7,
        storage_path="artifact-pack://1/0/1",
        size_bytes=1,
        content_hash=xxhash.xxh3_128_hexdigest(payload),
    )
    resolver = MagicMock(return_value={identity: artifact})
    monkeypatch.setattr(
        execution_module.execution_assertions,
        "assert_codec_capture",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        execution_module,
        "_locked_artifact_reference_rows",
        resolver,
    )
    monkeypatch.setattr(
        execution_module,
        "current_trial_schema",
        lambda: "trial_pkg_1_run_1",
    )
    monkeypatch.setattr(
        execution_module,
        "assert_artifact_refs",
        lambda *_args, **_kwargs: None,
    )
    storage = MagicMock()
    storage.get_bytes.return_value = payload
    storage_factory = MagicMock(return_value=storage)

    _records, _persist, snapshots = execution_module._validated_site_ai_records(
        MagicMock(),
        url="https://example.com/a",
        package=SimpleNamespace(id=11),
        contract=SimpleNamespace(
            record_identity=SimpleNamespace(url_to_record_cardinality="one")
        ),
        result=ScriptExecutionResult(
            script_path="/tmp/pkg/0.py",
            capture_id=1,
            capture_kind="get",
            script_id=7,
            result={
                "record_view": {
                    "artifact_refs": {"payload": {"artifact_id": 7}}
                }
            },
        ),
        stage=STAGING_STAGE,
        script_id=7,
        script_path="/tmp/pkg/0.py",
        artifact_storage_factory=storage_factory,
        stored_artifact_ids=(7,),
    )

    assert [snapshot.artifact_id for snapshot in snapshots] == [7]
    assert resolver.call_count == 1
    assert resolver.call_args.args[1] == frozenset({identity})
    storage_factory.assert_called_once_with()
    storage.get_bytes.assert_called_once_with(artifact.storage_path)


def test_nonisolated_nested_terminal_artifact_requires_root_trace(monkeypatch) -> None:
    from webarchiver.site_ai import execution as execution_module

    outer_identity = (7, None)
    nested_identity = (999, None)
    artifact_rows = {
        outer_identity: SimpleNamespace(id=7),
        nested_identity: SimpleNamespace(id=999),
    }
    resolver = MagicMock(return_value=artifact_rows)
    monkeypatch.setattr(
        execution_module.execution_assertions,
        "assert_codec_capture",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        execution_module,
        "_locked_artifact_reference_rows",
        resolver,
    )

    with pytest.raises(
        SiteAiAssertionError,
        match="outside this script transaction",
    ):
        execution_module._validated_site_ai_records(
            MagicMock(),
            url="https://example.com/a",
            package=SimpleNamespace(id=11),
            contract=SimpleNamespace(
                record_identity=SimpleNamespace(url_to_record_cardinality="one")
            ),
            result=ScriptExecutionResult(
                script_path="/tmp/pkg/0.py",
                capture_id=1,
                capture_kind="get",
                script_id=7,
                result={
                    "record_view": {
                        "artifact_refs": {
                            "payload": {
                                "artifact_id": 7,
                                "nested": {"artifact_id": 999},
                            }
                        }
                    }
                },
            ),
            stage=STAGING_STAGE,
            script_id=7,
            script_path="/tmp/pkg/0.py",
            artifact_storage_factory=MagicMock(),
            stored_artifact_ids=(7,),
        )

    resolver.assert_called_once()
    assert resolver.call_args.args[1] == frozenset(
        {outer_identity, nested_identity}
    )
