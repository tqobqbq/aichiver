from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from webarchiver.application.script_execution_types import ScriptExecutionResult
from webarchiver.script_runtime.binding import CaptureRecordWriteRequest
from webarchiver.site_ai.errors import SiteAiPlatformPersistenceError
from webarchiver.site_ai.records import STAGING_STAGE


def _isolated_service(monkeypatch, db: Session):
    from webarchiver.site_ai import execution as execution_module

    package = SimpleNamespace(
        id=11,
        apex_domain_id=2,
        script_id=7,
        package_path="/tmp/pkg",
        staging_run_id="run-13",
        status="staging",
        review_checkpoint_json={},
    )
    trial = SimpleNamespace(
        id=13,
        site_package_id=11,
        apex_domain_id=2,
        script_id=7,
        staging_run_id="run-13",
    )
    script = SimpleNamespace(id=7, script_path="/tmp/pkg/0.py")
    result = ScriptExecutionResult(
        script_path=script.script_path,
        capture_id=41,
        capture_kind="get",
        script_id=script.id,
        result={"status": "stored"},
    )

    def execute_with_script(*_args, **kwargs):
        writer = kwargs["capture_record_writer"]
        writer(
            CaptureRecordWriteRequest(
                capture_kind="get",
                capture_id=41,
                evidence={"status": "stored"},
                record_view={"source_url": "https://example.com/a"},
                stored_artifact_ids=(),
            )
        )
        return result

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
    service._record_site_ai_success = lambda *_args, **_kwargs: None
    service._finalize_site_ai_success = lambda *_args, **_kwargs: None

    monkeypatch.setattr(
        execution_module,
        "current_trial_run",
        lambda *_args, **_kwargs: trial,
    )
    monkeypatch.setattr(
        execution_module,
        "current_trial_schema",
        lambda: "trial_pkg_11_run_13",
    )
    monkeypatch.setattr(
        execution_module,
        "load_template_contract",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        execution_module,
        "_validated_site_ai_records",
        lambda *_args, **_kwargs: (
            [{"source_url": "https://example.com/a"}],
            True,
            (),
        ),
    )
    monkeypatch.setattr(
        execution_module,
        "_persist_site_ai_records",
        lambda *_args, **_kwargs: [SimpleNamespace(row_id=301)],
    )
    monkeypatch.setattr(
        execution_module,
        "_load_trial_records",
        lambda *_args, **_kwargs: [{"source_url": "https://example.com/a"}],
    )
    monkeypatch.setattr(
        execution_module,
        "_promote_trial_output_to_public",
        lambda *_args, **_kwargs: (
            [{"source_url": "https://example.com/a"}],
            {"status": "stored"},
            (),
        ),
    )
    monkeypatch.setattr(
        execution_module,
        "_public_persistence_savepoint",
        lambda _db: nullcontext(),
    )
    monkeypatch.setattr(
        execution_module,
        "record_trial_failure",
        lambda *_args, **_kwargs: pytest.fail(
            "a public commit failure must not become authored trial evidence"
        ),
    )
    return service, package


def test_isolated_public_unknown_before_commit_failure_is_typed_and_rolled_back(
    monkeypatch,
) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with Session(engine) as db:
        service, package = _isolated_service(monkeypatch, db)
        commit_error = RuntimeError("unknown before_commit failure")
        rollbacks: list[None] = []
        real_rollback = db.rollback

        def fail_before_commit(_session: Session) -> None:
            raise commit_error

        def tracked_rollback() -> None:
            rollbacks.append(None)
            real_rollback()

        event.listen(db, "before_commit", fail_before_commit)
        monkeypatch.setattr(db, "rollback", tracked_rollback)
        try:
            with pytest.raises(
                SiteAiPlatformPersistenceError,
                match="public settlement commit failed$",
            ) as exc_info:
                service.execute_package(
                    db,
                    url="https://example.com/a",
                    package=package,
                    stage=STAGING_STAGE,
                )
        finally:
            event.remove(db, "before_commit", fail_before_commit)

        assert exc_info.value.__cause__ is commit_error
        assert rollbacks == [None]
    engine.dispose()


def test_isolated_public_typed_commit_failure_is_preserved(monkeypatch) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with Session(engine) as db:
        service, package = _isolated_service(monkeypatch, db)
        commit_error = SiteAiPlatformPersistenceError("typed commit failure")

        def fail_before_commit(_session: Session) -> None:
            raise commit_error

        event.listen(db, "before_commit", fail_before_commit)
        try:
            with pytest.raises(SiteAiPlatformPersistenceError) as exc_info:
                service.execute_package(
                    db,
                    url="https://example.com/a",
                    package=package,
                    stage=STAGING_STAGE,
                )
        finally:
            event.remove(db, "before_commit", fail_before_commit)

        assert exc_info.value is commit_error
    engine.dispose()


def test_isolated_public_commit_and_rollback_failure_preserves_both_causes(
    monkeypatch,
) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with Session(engine) as db:
        service, package = _isolated_service(monkeypatch, db)
        commit_error = RuntimeError("commit failed")
        rollback_error = RuntimeError("rollback failed")
        real_rollback = db.rollback

        def fail_before_commit(_session: Session) -> None:
            raise commit_error

        event.listen(db, "before_commit", fail_before_commit)
        monkeypatch.setattr(
            db,
            "rollback",
            lambda: (_ for _ in ()).throw(rollback_error),
        )
        try:
            with pytest.raises(
                SiteAiPlatformPersistenceError,
                match="rollback was uncertain",
            ) as exc_info:
                service.execute_package(
                    db,
                    url="https://example.com/a",
                    package=package,
                    stage=STAGING_STAGE,
                )
        finally:
            event.remove(db, "before_commit", fail_before_commit)
            monkeypatch.setattr(db, "rollback", real_rollback)
            real_rollback()

        cause = exc_info.value.__cause__
        assert isinstance(cause, BaseExceptionGroup)
        assert cause.exceptions == (commit_error, rollback_error)
    engine.dispose()
