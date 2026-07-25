from unittest.mock import MagicMock, patch

import pytest

from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.replay.urlkey_index import ReplayUrlkeyIndexPersistenceError
from webarchiver.storage.factory import build_artifact_storage


def test_archive_service_uses_script_execution() -> None:
    service = ArchiveService()
    assert service.script_execution is not None


def test_render_capture_signature_exists() -> None:
    service = ArchiveService()
    assert callable(service.render_capture)


def test_run_next_frontier_forwards_only_direct_runtime_fields() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.frontier_runner = MagicMock()
    service.frontier_runner.run_next.return_value = {"status": "captured"}

    result = service.run_next_frontier(db)

    assert result == {"status": "captured"}
    service.frontier_runner.run_next.assert_called_once_with(db)


def test_run_next_frontier_can_disable_discovery_for_one_capture() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.frontier_runner = MagicMock()
    service.frontier_runner.run_next.return_value = {"status": "captured"}

    result = service.run_next_frontier(db, discover=False)

    assert result == {"status": "captured"}
    service.frontier_runner.run_next.assert_called_once_with(db, discover=False)


def test_run_next_frontier_forwards_excluded_urls() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.frontier_runner = MagicMock()
    service.frontier_runner.run_next.return_value = {"status": "captured"}

    result = service.run_next_frontier(db, discover=False, exclude_url_ids={3, 7})

    assert result == {"status": "captured"}
    service.frontier_runner.run_next.assert_called_once_with(
        db,
        discover=False,
        exclude_url_ids={3, 7},
    )


def test_capture_url_uses_script_execution() -> None:
    db = MagicMock()
    execution_result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        script_id=4,
        capture_id=12,
        capture_kind="get",
        result={"ok": True},
    )
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = execution_result

    result = service.capture_url(db, url="https://example.com")

    service.script_execution.execute_url.assert_called_once_with(db, url="https://example.com")
    assert result == {
        "url": "https://example.com",
        "script_path": "/tmp/script.py",
        "script_id": 4,
        "capture_id": 12,
        "capture_kind": "get",
        "result": {},
    }


def test_capture_url_can_disable_discovery_without_changing_default_call() -> None:
    db = MagicMock()
    execution_result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        script_id=4,
        capture_id=12,
        capture_kind="get",
        result={"ok": True},
    )
    service = ArchiveService()
    service.site_ai_generation = None
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = execution_result

    service.capture_url(db, url="https://example.com", discover=False)

    service.script_execution.execute_url.assert_called_once_with(
        db,
        url="https://example.com",
        discover=False,
    )


def test_capture_url_propagates_execution_boundary_persistence_failure() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.side_effect = ReplayUrlkeyIndexPersistenceError(
        "index unavailable"
    )

    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="index unavailable"):
        service.capture_url(db, url="https://example.com")


def test_capture_url_respects_site_ai_generation_policy() -> None:
    db = MagicMock()
    execution_result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        script_id=4,
        capture_id=12,
        capture_kind="get",
        result={"ok": True},
    )
    generation = MagicMock()
    service = ArchiveService(site_ai_generation=generation, site_ai_generation_policy=lambda payload, url: False)
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = execution_result

    result = service.capture_url(db, url="https://example.com")

    generation.maybe_generate_after_capture_result.assert_not_called()
    assert "site_ai_generation" not in result


def test_capture_url_projects_auto_generation_before_attaching_to_archive_payload() -> None:
    db = MagicMock()
    huge = "generation-marker-" + ("x" * 1_000_000)
    execution_result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        script_id=4,
        capture_id=12,
        capture_kind="get",
        result={},
    )
    generation = MagicMock()
    generation.maybe_generate_after_capture_result.return_value = {
        "status": "staging",
        "apex_domain_id": 3,
        "route_script_id": 0,
        "script_id": 7,
        "site_package_id": 8,
        "trial_run_id": 9,
        "signal": {"eligible": True, "reason": "threshold", "raw": huge},
        "agent": {"turns": [huge]},
        "validation": {"html": huge},
        "script_folder": {"source": huge},
    }
    service = ArchiveService(site_ai_generation=generation)
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = execution_result

    result = service.capture_url(db, url="https://example.com")

    assert result["site_ai_generation"] == {
        "status": "staging",
        "apex_domain_id": 3,
        "route_script_id": 0,
        "script_id": 7,
        "site_package_id": 8,
        "trial_run_id": 9,
        "signal": {"eligible": True, "reason": "threshold"},
    }
    assert "generation-marker" not in repr(result)


def test_capture_url_sets_selected_proxy_context() -> None:
    db = MagicMock()
    execution_result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        script_id=4,
        capture_id=12,
        capture_kind="get",
        result={"ok": True},
    )
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = execution_result

    with patch(
        "webarchiver.application.archive_service.use_capture_proxy"
    ) as mock_proxy_context:
        mock_proxy_context.return_value.__enter__.return_value = None
        mock_proxy_context.return_value.__exit__.return_value = None
        result = service.capture_url(db, url="https://example.com", proxy_url="http://proxy.local:8080")

    assert result["capture_id"] == 12
    mock_proxy_context.assert_called_once_with("http://proxy.local:8080")


def test_capture_url_with_script_uses_script_execution() -> None:
    db = MagicMock()
    execution_result = ScriptExecutionResult(
        script_path="/tmp/script.py",
        script_id=9,
        capture_id=15,
        capture_kind="post",
        result=None,
    )
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_with_script.return_value = execution_result

    result = service.capture_url_with_script(
        db,
        url="https://example.com",
        script_id=9,
    )

    service.script_execution.execute_with_script.assert_called_once_with(
        db,
        url="https://example.com",
        script_id=9,
        use_worker=False,
    )
    assert result == {
        "url": "https://example.com",
        "script_path": "/tmp/script.py",
        "script_id": 9,
        "capture_id": 15,
        "capture_kind": "post",
        "result": {},
    }


def test_capture_url_serializes_trial_blocked_result() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/a",
    )

    result = service.capture_url(db, url="https://example.com/a")

    assert result == {
        "url": "https://example.com/a",
        "status": "blocked_trial_quota",
        "error_kind": "quota_exhausted",
        "package_id": 5,
        "trial_run_id": 9,
        "reason": "trial_quota_exhausted",
        "next_action": "retry_later",
    }


def test_capture_url_serializes_hard_isolated_trial_success_without_child_fields() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = TrialCapturedResult(package_id=5, trial_run_id=9)

    result = service.capture_url(db, url="https://example.com/a")

    assert result == {
        "url": "https://example.com/a",
        "status": "trial_captured",
        "package_id": 5,
        "trial_run_id": 9,
    }
    assert "capture_id" not in result
    assert "capture_kind" not in result
    assert "script_id" not in result
    assert "script_path" not in result
    assert "payload" not in result
    assert "error" not in result


def test_capture_url_serializes_trial_execution_failure() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.side_effect = TrialExecutionError(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/a",
        error_kind="RuntimeError",
    )

    result = service.capture_url(db, url="https://example.com/a")

    assert result == {
        "url": "https://example.com/a",
        "status": "trial_failed",
        "error_kind": "runtime_error",
        "reason": "trial_execution_failed",
        "next_action": "review_package",
        "package_id": 5,
        "trial_run_id": 9,
    }


def test_render_capture_uses_script_execution() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.render_capture.return_value = "<html>capture</html>"

    result = service.render_capture(db, capture_kind="get", capture_id=3)

    assert result == "<html>capture</html>"
    service.script_execution.render_capture.assert_called_once_with(db, capture_kind="get", capture_id=3)


def test_run_next_frontier_uses_runner() -> None:
    db = MagicMock()
    service = ArchiveService()
    service.frontier_runner = MagicMock()
    service.frontier_runner.run_next.return_value = {"capture_id": 2}

    result = service.run_next_frontier(db)

    assert result == {"capture_id": 2}
    service.frontier_runner.run_next.assert_called_once_with(db)


def test_build_artifact_storage_uses_configured_local_root(tmp_path) -> None:
    configured_root = tmp_path / "artifacts"
    settings = type(
        "Settings",
        (),
        {
            "local_artifact_root": str(configured_root),
            "local_artifact_packfile_max_bytes": 4096,
        },
    )()

    with patch("webarchiver.storage.factory.get_settings", return_value=settings):
        storage = build_artifact_storage()

    assert storage.root == configured_root
    assert storage.packfile_max_bytes == 4096


def test_bootstrap_uses_configured_scripts_root(tmp_path) -> None:
    scripts_root = tmp_path / "scripts"
    settings = type("Settings", (), {"scripts_root": str(scripts_root)})()
    db = MagicMock()
    create_tables_fn = MagicMock()
    ensure_codebooks_fn = MagicMock()
    ensure_seed_script_registration_fn = MagicMock()
    ensure_default_route_script_registration_fn = MagicMock()

    service = ArchiveService(
        settings_provider=lambda: settings,
        create_tables_fn=create_tables_fn,
        ensure_codebooks_fn=ensure_codebooks_fn,
        ensure_seed_script_registration_fn=ensure_seed_script_registration_fn,
        ensure_default_route_script_registration_fn=ensure_default_route_script_registration_fn,
    )
    result = service.bootstrap(db)

    create_tables_fn.assert_called_once_with()
    ensure_codebooks_fn.assert_called_once_with(db)
    ensure_default_route_script_registration_fn.assert_called_once_with(db, scripts_root)
    registered_paths = [call.args[1] for call in ensure_seed_script_registration_fn.call_args_list]
    assert registered_paths == [
        str(scripts_root / "domain" / "example_com.py"),
        str(scripts_root / "domain" / "playwright_baseline.py"),
        str(scripts_root / "domain" / "post_baseline.py"),
    ]
    assert result == {"seed_script_count": 4}
