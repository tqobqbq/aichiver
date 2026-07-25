from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.db.models import SiteAiRecordView
from webarchiver.db.session import ScriptSessionCommitError
from webarchiver.replay.urlkey_index import CaptureReplayPersistenceIdentity
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    CaptureSettlementReceipt,
    CaptureRecordWriteReceipt,
    CaptureRecordWriteRequest,
    RecordedCapture,
    ScriptRecordPersistenceError,
    ScriptRuntime,
    current_runtime,
)
from webarchiver.site_ai.records import PRODUCTION_STAGE


def _record_row(db: Session, record: dict[str, object]) -> SiteAiRecordView:
    row = SiteAiRecordView(
        id=1,
        apex_domain_id=2,
        site_package_id=11,
        script_id=7,
        source_url=str(record["source_url"]),
        record_key="article:1",
        record_type="article",
        stage=PRODUCTION_STAGE,
        staging_run_id="",
        record_json=dict(record),
        artifact_refs_json=None,
        is_deleted=False,
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("mutation", ["orm_without_autoflush", "raw_sql"])
def test_render_record_mutation_fails_content_proof(
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    from webarchiver.site_ai import execution

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    SiteAiRecordView.__table__.create(engine)
    db = Session(engine, autoflush=False, expire_on_commit=False)
    row: SiteAiRecordView | None = None
    original = {"source_url": "https://example.com/a", "title": "original"}

    def store(store_db: Session, **_kwargs: object) -> list[SiteAiRecordView]:
        nonlocal row
        row = _record_row(store_db, original)
        return [row]

    def render(*_args: object, **_kwargs: object) -> object:
        assert row is not None
        changed = {**original, "title": "changed"}
        if mutation == "orm_without_autoflush":
            row.record_json = changed
        else:
            db.connection().exec_driver_sql(
                "UPDATE site_ai_record_views SET record_json = ? WHERE id = 1",
                (json.dumps(changed, separators=(",", ":")),),
            )
        return object()

    monkeypatch.setattr(execution, "store_record_views", store)
    monkeypatch.setattr(execution, "render_site_package_url", render)
    monkeypatch.setattr(
        execution,
        "assert_render_contains_record",
        lambda *_args, **_kwargs: None,
    )
    try:
        with pytest.raises(
            ScriptRecordPersistenceError,
            match="changed before root transaction settlement",
        ):
            execution._persist_site_ai_records(
                db,
                url="https://example.com/a",
                package=SimpleNamespace(id=11, package_path="/tmp/pkg"),
                contract=object(),
                records=[original],
                persist=True,
                stage=PRODUCTION_STAGE,
                staging_run_id="",
                script_id=7,
            )
    finally:
        db.rollback()
        db.close()
        engine.dispose()


def test_authored_render_commit_rolls_back_entire_script_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import execution

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    SiteAiRecordView.__table__.create(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE settlement_events (kind TEXT PRIMARY KEY)"
        )
    db = Session(engine, expire_on_commit=False)
    record = {"source_url": "https://example.com/a", "title": "A"}

    def store(store_db: Session, **_kwargs: object) -> list[SiteAiRecordView]:
        return [_record_row(store_db, record)]

    def authored_render(*_args: object, **_kwargs: object) -> object:
        db.commit()
        return object()

    monkeypatch.setattr(execution, "store_record_views", store)
    monkeypatch.setattr(execution, "render_site_package_url", authored_render)
    monkeypatch.setattr(
        execution,
        "assert_render_contains_record",
        lambda *_args, **_kwargs: None,
    )
    receipt = CaptureSettlementReceipt(
        capture=CaptureReplayPersistenceIdentity("get", 77, "0" * 64),
        artifacts=(),
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.capture_settlement_receipt",
        lambda *_args, **_kwargs: receipt,
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.verify_capture_settlement_relationships",
        lambda *_args, **_kwargs: None,
    )

    def writer(request: CaptureRecordWriteRequest) -> CaptureRecordWriteReceipt:
        db.connection().exec_driver_sql(
            "INSERT INTO settlement_events(kind) VALUES ('governance')"
        )
        identities = execution._persist_site_ai_records(
            db,
            url="https://example.com/a",
            package=SimpleNamespace(id=11, package_path="/tmp/pkg"),
            contract=object(),
            records=[dict(request.record_view or {})],
            persist=True,
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            script_id=7,
        )
        return CaptureRecordWriteReceipt(
            evidence=dict(request.evidence),
            record_count=1,
            saved_record_count=1,
            record_identities=tuple(identities),
        )

    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/render-commit.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=MagicMock(return_value={}),
            clear=MagicMock(),
        ),
        rate_limiter=object(),
        capture_record_writer=writer,
    )

    def capture_url(**_kwargs: object) -> None:
        db.connection().exec_driver_sql(
            "INSERT INTO settlement_events(kind) VALUES ('capture'), ('replay')"
        )
        bound = current_runtime()
        bound.record_platform_store(recorded)
        bound.write_capture_record(recorded, record)

    service = ScriptExecutionService(
        load_script_module_fn=lambda _path: SimpleNamespace(
            __file__="/tmp/render-commit.py",
            capture_url=capture_url,
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    try:
        with pytest.raises(
            ScriptSessionCommitError,
            match="platform settlement authorization",
        ):
            service.execute_with_script(
                db,
                url="https://example.com/a",
                script_id=7,
                script_path="/tmp/render-commit.py",
                capture_record_writer=writer,
            )

        assert db.query(SiteAiRecordView).count() == 0
        events = db.connection().exec_driver_sql(
            "SELECT kind FROM settlement_events"
        ).all()
        assert events == []
        assert runtime.persistence_uow.has_pending_platform_store is False
        assert runtime.record_uow.pending_records == []
    finally:
        db.rollback()
        db.close()
        engine.dispose()
