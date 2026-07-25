from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.script_execution_types import ScriptExecutionResult
from webarchiver.db.models import Artifact, GetCapture


def test_application_archive_service_supports_explicit_dependency_injection() -> None:
    script_execution = MagicMock()
    frontier_runner = MagicMock()
    create_tables_fn = MagicMock()
    ensure_codebooks_fn = MagicMock()
    ensure_seed_script_registration_fn = MagicMock()
    ensure_default_route_script_registration_fn = MagicMock()
    settings_provider = MagicMock(return_value=SimpleNamespace(scripts_root="/tmp/project/scripts"))
    db = MagicMock()

    service = ArchiveService(
        script_execution=script_execution,
        frontier_runner=frontier_runner,
        settings_provider=settings_provider,
        create_tables_fn=create_tables_fn,
        ensure_codebooks_fn=ensure_codebooks_fn,
        ensure_seed_script_registration_fn=ensure_seed_script_registration_fn,
        ensure_default_route_script_registration_fn=ensure_default_route_script_registration_fn,
    )
    result = service.bootstrap(db)

    create_tables_fn.assert_called_once_with()
    ensure_codebooks_fn.assert_called_once_with(db)
    ensure_default_route_script_registration_fn.assert_called_once_with(
        db, Path("/tmp/project/scripts")
    )
    assert [call.args[1] for call in ensure_seed_script_registration_fn.call_args_list] == [
        "/tmp/project/scripts/domain/example_com.py",
        "/tmp/project/scripts/domain/playwright_baseline.py",
        "/tmp/project/scripts/domain/post_baseline.py",
    ]
    assert result == {"seed_script_count": 4}


def test_archive_service_capture_url_with_script_can_use_worker_boundary(monkeypatch) -> None:
    script_execution = MagicMock()
    script_execution.execute_with_script.return_value = ScriptExecutionResult(
        script_path="/tmp/generated.py",
        script_id=7,
        capture_id=11,
        capture_kind="get",
        result={
            "capture_id": 11,
            "capture_kind": "get",
            "artifact_id": 99,
            "html": "<html>must not reach Archive</html>",
            "raw_bytes": b"must not reach Archive",
            "record_view": {"body": "must not reach Archive"},
        },
        worker_logs=[{"stage": "capture", "event": "worker_completed"}],
    )
    service = ArchiveService(script_execution=script_execution)
    db = MagicMock()

    result = service.capture_url_with_script(db, url="https://example.com", script_id=7, use_worker=True)

    script_execution.execute_with_script.assert_called_once_with(
        db,
        url="https://example.com",
        script_id=7,
        use_worker=True,
    )
    assert result["capture_id"] == 11
    assert result["result"] == {
        "artifact_id": 99,
    }
    assert result["worker_logs"] == [{"stage": "capture", "event": "worker_completed"}]


def test_archive_uses_only_typed_saved_record_count() -> None:
    script_execution = MagicMock()
    service = ArchiveService(script_execution=script_execution)
    db = MagicMock()
    authored_claim = {
        "saved_information_summary": {"saved_record_count": 999},
    }
    script_execution.execute_with_script.return_value = ScriptExecutionResult(
        script_path="/tmp/generated.py",
        script_id=7,
        capture_id=11,
        capture_kind="get",
        result=authored_claim,
        saved_record_count=3,
    )

    trusted = service.capture_url_with_script(
        db,
        url="https://example.com",
        script_id=7,
    )

    assert trusted["result"] == {
        "saved_information_summary": {"saved_record_count": 3},
    }

    script_execution.execute_with_script.return_value = ScriptExecutionResult(
        script_path="/tmp/generated.py",
        script_id=7,
        capture_id=12,
        capture_kind="get",
        result=authored_claim,
    )

    untrusted = service.capture_url_with_script(
        db,
        url="https://example.com",
        script_id=7,
    )

    assert untrusted["result"] == {}


def test_archive_service_capture_url_with_script_can_include_readability_signal(monkeypatch) -> None:
    class _FakeQuery:
        def __init__(self, row: object | None) -> None:
            self.row = row

        def filter(self, *_args: object) -> "_FakeQuery":
            return self

        def one_or_none(self) -> object | None:
            return self.row

    class _FakeStorage:
        def get_bytes(self, key: str) -> bytes:
            assert key == "get-artifacts/11.html"
            return (
                b"<html><body><main><article><h1>Useful article</h1>"
                b"<p>This generated trial captured enough focused article body text to be useful "
                b"for benchmark review and avoid accepting a template-only page.</p>"
                b"<p>A second paragraph adds more natural language evidence for the readability gate.</p>"
                b"</article></main></body></html>"
            )

    capture = SimpleNamespace(id=11, artifact_id=99)
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/11.html",
        size_bytes=320,
    )

    class _NestedTx:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    db = SimpleNamespace(
        query=lambda model: _FakeQuery(
            capture if model is GetCapture else artifact if model is Artifact else None
        ),
        begin_nested=lambda: _NestedTx(),
        add=lambda row: None,
        flush=lambda: None,
        commit=lambda: None,  # the index upsert rides its own commit
    )
    script_execution = MagicMock()
    script_execution.execute_with_script.return_value = ScriptExecutionResult(
        script_path="/tmp/generated.py",
        script_id=7,
        capture_id=11,
        capture_kind="get",
        result={"capture_id": 11, "capture_kind": "get"},
    )
    monkeypatch.setattr(
        "webarchiver.application.archive_service.build_artifact_storage",
        lambda: _FakeStorage(),
        raising=False,
    )
    service = ArchiveService(script_execution=script_execution)

    result = service.capture_url_with_script(
        db,
        url="https://example.com/article/1",
        script_id=7,
        use_worker=True,
        include_readability_signal=True,
    )

    assert result["readable_text_extraction"]["extractor"] == "webarchiver-readable-html-text-fallback"
    assert result["readable_text_extraction"]["readability_signal"]["is_probably_readable"] is True
    assert result["readable_text_extraction"]["readability_signal"]["score"] >= 100


def test_archive_readability_signal_skips_unbounded_unknown_backend_reads(
    monkeypatch,
) -> None:
    class _FakeQuery:
        def __init__(self, row: object | None) -> None:
            self.row = row

        def filter(self, *_args: object) -> "_FakeQuery":
            return self

        def one_or_none(self) -> object | None:
            return self.row

    class _UnboundedOnlyStorage:
        def get_bytes(self, _key: str) -> bytes:
            raise AssertionError("large Artifact must not be read in full")

    capture = SimpleNamespace(id=11, artifact_id=99)
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/large.html",
        size_bytes=10 * 1024 * 1024,
    )
    db = SimpleNamespace(
        query=lambda model: _FakeQuery(
            capture if model is GetCapture else artifact if model is Artifact else None
        )
    )
    script_execution = MagicMock()
    script_execution.execute_with_script.return_value = ScriptExecutionResult(
        script_path="/tmp/generated.py",
        script_id=7,
        capture_id=11,
        capture_kind="get",
        result={"capture_id": 11, "capture_kind": "get"},
    )
    monkeypatch.setattr(
        "webarchiver.application.archive_service.build_artifact_storage",
        lambda: _UnboundedOnlyStorage(),
    )

    result = ArchiveService(script_execution=script_execution).capture_url_with_script(
        db,
        url="https://example.com/article/large",
        script_id=7,
        include_readability_signal=True,
    )

    assert "readable_text_extraction" not in result
