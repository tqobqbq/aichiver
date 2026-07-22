from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import Artifact, ArtifactFile, GetCapture
from webarchiver.db.session import (
    bind_trial_schema,
    current_trial_schema,
    reset_trial_schema,
)
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.site_ai.records import STAGING_STAGE
from webarchiver.storage import factory as storage_factory
from webarchiver.storage.factory import (
    build_artifact_storage,
    remove_trial_artifact_storage,
    trial_artifact_storage_root,
)
from webarchiver.storage.shared import store_artifact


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


def test_staging_capture_validation_runs_in_trial_context_but_record_view_write_is_public(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    schema = "trial_pkg_11_run_13"
    events: list[tuple[str, str | None]] = []
    package = SimpleNamespace(
        id=11,
        package_path="/tmp/pkg",
        staging_run_id="staging-run",
        status="staging",
    )
    trial = SimpleNamespace(id=13, script_id=None)
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    contract = SimpleNamespace(
        record_identity=SimpleNamespace(url_to_record_cardinality="one"),
    )

    @contextmanager
    def trial_context():
        token = bind_trial_schema(schema)
        try:
            yield
        finally:
            reset_trial_schema(token)

    def execute_with_script(*args, **kwargs):
        _ = args, kwargs
        events.append(("capture", current_trial_schema()))
        return ScriptExecutionResult(
            script_path=script.script_path,
            capture_id=1,
            capture_kind="get",
            script_id=script.id,
            result={"record_view": {"source_url": "https://example.com/a", "title": "A"}},
        )

    def assert_codec_capture(*args, **kwargs):
        _ = args, kwargs
        events.append(("capture_validation", current_trial_schema()))
        return None

    def store_record_views(*args, **kwargs):
        _ = args, kwargs
        events.append(("record_view_write", current_trial_schema()))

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

    monkeypatch.setattr(execution_module, "current_trial_run", lambda *_args, **_kwargs: trial)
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
        "record_trial_success",
        lambda *_args, **_kwargs: events.append(("trial_governance", current_trial_schema())),
    )

    result = service.execute_package(
        SimpleNamespace(),
        url="https://example.com/a",
        package=package,
        stage=STAGING_STAGE,
    )

    assert result.trial_run_id == trial.id
    assert result.trial_run_id == trial.id
    assert events == [
        ("capture", schema),
        ("capture_validation", schema),
        ("record_view_write", None),
        ("render_validation", None),
        ("trial_governance", None),
    ]


def test_staging_worker_execution_fails_closed_before_crossing_process_boundary(
    monkeypatch,
) -> None:
    from webarchiver.site_ai import execution as execution_module

    package = SimpleNamespace(
        id=11,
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
    monkeypatch.setattr(execution_module, "current_trial_run", lambda *_args, **_kwargs: trial)
    monkeypatch.setattr(
        execution_module,
        "record_trial_failure",
        lambda *_args, **_kwargs: calls.append("failure"),
    )

    with pytest.raises(TrialExecutionError) as exc_info:
        service.execute_package(
            SimpleNamespace(),
            url="https://example.com/a",
            package=package,
            stage=STAGING_STAGE,
            use_worker=True,
        )

    assert exc_info.value.error_kind == "trial_worker_isolation_unsupported"
    assert calls == ["failure"]


def test_trial_artifacts_are_promoted_and_rewritten_before_public_record_write(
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

        token = bind_trial_schema(schema)
        try:
            trial_artifact = store_artifact(trial_db, b"trial-only", None)
            trial_db.commit()
            GetCapture.__table__.create(trial_engine)
            captured_at = datetime(2026, 7, 21, 12, 34, 56, tzinfo=UTC)
            trial_db.add(
                GetCapture(
                    id=41,
                    url_id=1,
                    script_id=7,
                    artifact_id=trial_artifact.id,
                    artifact_processor_script_id=0,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                    started_at=captured_at,
                    finished_at=captured_at,
                )
            )
            trial_db.commit()
        finally:
            reset_trial_schema(token)
        assert trial_artifact.id == production_artifact.id == 1

        package = SimpleNamespace(
            id=11,
            apex_domain_id=2,
            script_id=7,
            package_path="/tmp/pkg",
            staging_run_id="staging-run",
            status="staging",
        )
        trial = SimpleNamespace(id=13, script_id=None)
        script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
        contract = SimpleNamespace(
            record_identity=SimpleNamespace(url_to_record_cardinality="one"),
            runtime_asserts=SimpleNamespace(artifact_refs_must_exist=True),
            resolve_record=lambda record: (SimpleNamespace(), record),
        )
        persisted_records: list[dict[str, object]] = []

        @contextmanager
        def isolated_trial_context():
            context_token = bind_trial_schema(schema)
            try:
                yield trial_db
            finally:
                reset_trial_schema(context_token)

        def execute_with_script(execution_db, **_kwargs):
            assert execution_db is trial_db
            return ScriptExecutionResult(
                script_path=script.script_path,
                capture_id=41,
                capture_kind="get",
                script_id=script.id,
                is_trial=True,
                trial_run_id=trial.id,
                result={
                    "artifact_id": trial_artifact.id,
                    "response_artifact_id": trial_artifact.id,
                    "capture_id": 41,
                    "request_body_id": 19,
                    "record_view": {
                        "source_url": "https://example.com/a",
                        "title": "A",
                        "body": f"literal {trial_artifact.storage_path}",
                        "artifact_id": trial_artifact.id,
                        "capture_id": 41,
                        "request_body_id": 19,
                        "artifact_refs": {
                            "by_id": trial_artifact.id,
                            "by_path": trial_artifact.storage_path,
                            "metadata": {
                                "artifact_id": trial_artifact.id,
                                "script_id": 999,
                            },
                        },
                    },
                },
            )

        service = execution_module.SiteAiExecutionService(
            load_script_module_fn=lambda _path: None,
            execute_with_script=execute_with_script,
            artifact_storage_factory=build_artifact_storage,
        )
        service.route_package_script = lambda *_args, **_kwargs: execution_module.SiteAiRouteSelection(
            route_name="0",
            script=script,
        )
        service.trial_context = lambda *_args, **_kwargs: isolated_trial_context()

        monkeypatch.setattr(execution_module, "current_trial_run", lambda *_args, **_kwargs: trial)
        monkeypatch.setattr(execution_module, "load_template_contract", lambda *_args, **_kwargs: contract)
        monkeypatch.setattr(
            execution_module.execution_assertions,
            "assert_codec_capture",
            lambda *_args, **_kwargs: None,
        )
        monkeypatch.setattr(
            execution_module,
            "store_record_views",
            lambda _db, **kwargs: persisted_records.extend(kwargs["records"]) or [],
        )
        monkeypatch.setattr(execution_module, "render_site_package_url", lambda *_args, **_kwargs: object())
        monkeypatch.setattr(execution_module, "assert_render_contains_record", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(execution_module, "record_trial_success", lambda *_args, **_kwargs: None)

        result = service.execute_package(
            public_db,
            url="https://example.com/a",
            package=package,
            stage=STAGING_STAGE,
        )

        assert isinstance(result, TrialCapturedResult)
        assert result.package_id == package.id
        assert result.trial_run_id == trial.id
        assert len(persisted_records) == 1
        record = persisted_records[0]
        promoted_id = record["artifact_refs"]["by_id"]
        assert isinstance(promoted_id, int)
        assert promoted_id != trial_artifact.id
        promoted = public_db.get(Artifact, promoted_id)
        assert promoted is not None
        assert record["artifact_refs"]["by_path"] == promoted.storage_path
        assert record["artifact_refs"]["metadata"] == {
            "artifact_id": promoted_id,
            "script_id": 999,
        }
        assert record["artifact_id"] == trial_artifact.id
        assert record["capture_id"] == 41
        assert record["request_body_id"] == 19
        assert record["body"] == f"literal {trial_artifact.storage_path}"
        assert record["crawl_time"] == captured_at.isoformat()
        assert public_db.get(Artifact, production_artifact.id) is cached_production
        public_storage = build_artifact_storage()
        assert public_storage.get_bytes(cached_production.storage_path) == b"production"
        assert public_storage.get_bytes(promoted.storage_path) == b"trial-only"
    finally:
        public_db.close()
        trial_db.close()
        public_engine.dispose()
        trial_engine.dispose()
