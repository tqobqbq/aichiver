from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.replay.urlkey_index import ReplayCaptureIdentityMismatchError
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    CaptureRecordWriteReceipt,
    NestedCaptureRecordError,
    RecordedCapture,
    ScriptRuntime,
    commit_runtime_unit_of_work,
)


def _runtime(db, *, writer) -> ScriptRuntime:
    return ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/root.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=MagicMock(return_value={}),
            clear=MagicMock(),
        ),
        rate_limiter=object(),
        capture_record_writer=writer,
    )


def _capture(capture_id: int) -> RecordedCapture:
    return RecordedCapture(
        kind="get",
        id=capture_id,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )


def _child(runtime: ScriptRuntime) -> ScriptRuntime:
    return runtime.child(
        script_id=8,
        script_path="/tmp/child.py",
        action="capture",
        url="https://example.com/child",
    )


def test_auxiliary_child_capture_joins_root_without_consuming_writer(
    monkeypatch,
) -> None:
    db = MagicMock()
    writer = MagicMock()
    runtime = _runtime(db, writer=writer)
    child = _child(runtime)
    captured = _capture(81)
    child.record_platform_store(captured)

    assert child.write_capture_record(captured, None) is captured
    assert child.primary_capture() is captured
    assert runtime.primary_capture() is None
    assert [
        receipt.capture.key
        for receipt in runtime.persistence_uow.pending_platform_stores
    ] == [("get", 81)]
    assert runtime.capture_record_receipt is None
    assert runtime.record_uow.rejection_reason is None
    writer.assert_not_called()

    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        lambda *_args, **_kwargs: True,
    )
    commit_runtime_unit_of_work(db, runtime)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_child_record_before_root_poison_prevents_any_writer_or_commit() -> None:
    db = MagicMock()
    writer = MagicMock()
    runtime = _runtime(db, writer=writer)
    child = _child(runtime)

    with pytest.raises(NestedCaptureRecordError, match="root script frame"):
        child.write_capture_record(_capture(81), {"title": "child"})
    with pytest.raises(NestedCaptureRecordError, match="root script frame"):
        runtime.write_capture_record(_capture(80), {"title": "root"})
    with pytest.raises(NestedCaptureRecordError, match="root script frame"):
        commit_runtime_unit_of_work(db, runtime)

    writer.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_root_receipt_survives_child_rejection_until_root_is_rolled_back() -> None:
    db = MagicMock()
    writer = MagicMock(
        return_value=CaptureRecordWriteReceipt(
            evidence={"page_topic_score": 4},
            record_count=0,
            saved_record_count=0,
            record_identities=(),
        )
    )
    runtime = _runtime(db, writer=writer)
    root_capture = _capture(80)
    runtime.write_capture_record(root_capture, None)
    root_receipt = runtime.capture_record_receipt

    with pytest.raises(NestedCaptureRecordError, match="root script frame"):
        _child(runtime).write_capture_record(_capture(81), {"title": "child"})

    assert runtime.capture_record_receipt is root_receipt
    writer.assert_called_once()
    with pytest.raises(NestedCaptureRecordError, match="root script frame"):
        commit_runtime_unit_of_work(db, runtime)
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()
    assert runtime.capture_record_receipt is None


def test_different_url_primary_capture_never_reaches_commit(monkeypatch) -> None:
    db = MagicMock()
    writer = MagicMock(
        return_value=CaptureRecordWriteReceipt(
            evidence={},
            record_count=0,
            saved_record_count=0,
            record_identities=(),
        )
    )
    runtime = _runtime(db, writer=writer)
    captured = _capture(80)

    def capture_url(**_kwargs) -> None:
        runtime.record_platform_store(captured)
        runtime.write_capture_record(captured, None)

    def reject_wrong_url(_db, **kwargs):
        assert kwargs["expected_url"] == "https://example.com/root"
        raise ReplayCaptureIdentityMismatchError(
            "capture belongs to https://example.com/other"
        )

    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        reject_wrong_url,
    )
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/root.py",
                capture_url=capture_url,
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)

    with pytest.raises(ReplayCaptureIdentityMismatchError, match="belongs"):
        service.execute_with_script(
            db,
            url="https://example.com/root",
            script_id=7,
            script_path="/tmp/root.py",
            capture_record_writer=writer,
        )

    writer.assert_called_once()
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()
