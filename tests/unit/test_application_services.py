from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
from webarchiver.db.models import GetArtifact, GetCapture


def test_application_archive_service_supports_explicit_dependency_injection() -> None:
    script_execution = MagicMock()
    frontier_runner = MagicMock()
    create_tables_fn = MagicMock()
    ensure_codebooks_fn = MagicMock()
    ensure_seed_script_registration_fn = MagicMock()
    settings_provider = MagicMock(return_value=SimpleNamespace(scripts_root="/tmp/project/scripts"))
    db = MagicMock()

    service = ArchiveService(
        script_execution=script_execution,
        frontier_runner=frontier_runner,
        settings_provider=settings_provider,
        create_tables_fn=create_tables_fn,
        ensure_codebooks_fn=ensure_codebooks_fn,
        ensure_seed_script_registration_fn=ensure_seed_script_registration_fn,
    )
    result = service.bootstrap(db)

    create_tables_fn.assert_called_once_with()
    ensure_codebooks_fn.assert_called_once_with(db)
    assert [call.args[1] for call in ensure_seed_script_registration_fn.call_args_list] == [
        "/tmp/project/scripts/domain/example_com.py",
        "/tmp/project/scripts/domain/requests_baseline.py",
        "/tmp/project/scripts/domain/playwright_baseline.py",
        "/tmp/project/scripts/domain/post_baseline.py",
    ]
    assert result == {"seed_script_count": 4}


def test_archive_service_capture_url_with_script_can_use_worker_boundary() -> None:
    script_execution = MagicMock()
    script_execution.execute_with_script.return_value = SimpleNamespace(
        script_path="/tmp/generated.py",
        script_id=7,
        capture_id=11,
        capture_kind="get",
        result={"capture_id": 11, "capture_kind": "get"},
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
    assert result["worker_logs"] == [{"stage": "capture", "event": "worker_completed"}]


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
    artifact = SimpleNamespace(id=99, storage_path="get-artifacts/11.html")

    class _NestedTx:
        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

    db = SimpleNamespace(
        query=lambda model: _FakeQuery(
            capture if model is GetCapture else artifact if model is GetArtifact else None
        ),
        begin_nested=lambda: _NestedTx(),
        add=lambda row: None,
        flush=lambda: None,
    )
    script_execution = MagicMock()
    script_execution.execute_with_script.return_value = SimpleNamespace(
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


def test_application_generated_workflow_supports_explicit_dependency_injection() -> None:
    provider = MagicMock()
    provider.evaluate.return_value = {"stage": "evaluate", "trial_count": 0}
    archive_service = MagicMock()
    analyze_domain_fn = MagicMock(return_value={"suggested_script_name": "generated_from_injection"})
    generate_script_fn = MagicMock(
        return_value={"script_name": "generated_from_injection", "script_path": "/tmp/generated_from_injection.py"}
    )
    register_generated_script_fn = MagicMock(return_value=SimpleNamespace(id=4, status=SimpleNamespace(value="draft")))
    get_router_map_fn = MagicMock(return_value={"example.com": "generated/generated_from_injection.py"})
    db = MagicMock()

    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=archive_service,
        analyze_domain_fn=analyze_domain_fn,
        generate_script_fn=generate_script_fn,
        register_generated_script_fn=register_generated_script_fn,
        get_router_map_fn=get_router_map_fn,
    )
    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/thread/1"}],
        apex_domain="example.com",
    )

    analyze_domain_fn.assert_called_once_with(provider, [{"url": "https://example.com/thread/1"}])
    generate_script_fn.assert_called_once_with(
        provider,
        {"suggested_script_name": "generated_from_injection"},
        [{"url": "https://example.com/thread/1"}],
    )
    register_generated_script_fn.assert_called_once_with(
        db,
        "/tmp/generated_from_injection.py",
    )
    provider.evaluate.assert_called_once_with(
        archive_service=archive_service,
        db=db,
        script_id=4,
        trial_urls=None,
    )
    assert result["registration"] == {
        "script_id": 4,
        "status": "draft",
        "router_registered": True,
        "router_target": "generated/generated_from_injection.py",
    }
