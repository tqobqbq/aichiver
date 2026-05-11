from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.generated_workflow import GeneratedScriptWorkflow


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
