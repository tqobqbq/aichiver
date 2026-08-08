from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.site_ai import authoring_tool_broker as broker_module
from webarchiver.site_ai import review_assets
from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.authoring_tool_broker import (
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    forward_request_from_env,
)
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV


def _request(name: str, arguments: dict[str, object], request_id: int) -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def _payload(response: dict[str, object] | None) -> dict[str, object]:
    assert response is not None
    result = response["result"]
    assert isinstance(result, dict)
    content = result["content"]
    assert isinstance(content, list)
    payload = json.loads(content[0]["text"])
    assert isinstance(payload, dict)
    return payload


def test_broker_uses_one_fresh_host_scope_per_tool_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    events: list[str] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        events.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        events.append("close")

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        package_path=package,
        reference_root=reference,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert "WEBARCHIVER_DATABASE_URL" not in capability.environment()

        ping = forward_request_from_env(
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        )
        assert ping == {"jsonrpc": "2.0", "id": 1, "result": {}}
        assert events == []

        written = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {"files": [{"path": "nested/value.txt", "content": "one"}]},
                    2,
                )
            )
        )
        assert written["status"] == "ok"
        assert events == ["open", "close"]

        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "nested/value.txt",
                                "expected_sha256": written["items"][0]["sha256"],
                                "replacements": [{"old": "one", "new": "two"}],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert patched["status"] == "ok"
        assert patched["items"][0]["action"] == "patched"
        assert events == ["open", "close", "open", "close"]

        read = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "nested/value.txt"}]},
                    4,
                )
            )
        )
        assert read["items"][0]["content"] == "two"
        assert events == ["open", "close", "open", "close", "open", "close"]
        socket_path = capability.socket_path

    assert not socket_path.exists()
    assert (package / "nested" / "value.txt").read_text() == "two"


def test_broker_live_response_handle_spans_calls_but_not_serve_lifetimes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    events: list[str] = []
    network_calls: list[str] = []
    context_caches: list[dict[str, object]] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        events.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        events.append("close")

    real_context = broker_module.SiteAiToolContext

    def make_context(**kwargs):
        context_caches.append(kwargs["live_response_cache"])
        return real_context(**kwargs)

    class Throttle:
        def reserve(self, *_args, **_kwargs):
            return SimpleNamespace(
                allowed=True,
                retry_after_seconds=0.0,
                cost=1,
            )

    body = "0123456789continuation"

    def fetch(url: str, **_kwargs: object) -> object:
        network_calls.append(url)
        return SimpleNamespace(
            html=body,
            text_content=None,
            raw_bytes=body.encode(),
            content_type="text/html; charset=utf-8",
            status_code=200,
            final_url=url,
        )

    monkeypatch.setattr(broker_module, "SiteAiToolContext", make_context)
    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", Throttle)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        fetch,
    )
    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        package_path=package,
        reference_root=reference,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        first = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {
                        "url": "https://example.test/entry",
                        "route_id": "direct",
                        "body_chars": 5,
                    },
                    20,
                )
            )
        )
        continued = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {
                        "response_handle": first["response_handle"],
                        "body_offset": 5,
                        "body_chars": 7,
                    },
                    21,
                )
            )
        )

        assert continued["response_handle"] == first["response_handle"]
        assert continued["body_chunk"] == body[5:12]
        assert network_calls == ["https://example.test/entry"]
        assert context_caches[0] is context_caches[1]
        first_lifetime_cache = context_caches[0]
        assert first["response_handle"] in first_lifetime_cache

    assert first_lifetime_cache == {}
    assert events == ["open", "close", "open", "close"]

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        expired = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {"response_handle": first["response_handle"]},
                    22,
                )
            )
        )

        assert expired == {
            "status": "error",
            "error": "unknown_response_handle",
        }
        assert context_caches[2] is not first_lifetime_cache
        second_lifetime_cache = context_caches[2]

    assert second_lifetime_cache == {}
    assert network_calls == ["https://example.test/entry"]


def test_broker_rejects_a_forged_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    @contextmanager
    def sessions():
        raise AssertionError("an unauthenticated request must not open a DB scope")
        yield  # pragma: no cover

    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        package_path=package,
        reference_root=reference,
    )
    with broker.serve() as capability:
        monkeypatch.setenv(BROKER_SOCKET_ENV, str(capability.socket_path))
        monkeypatch.setenv(BROKER_TOKEN_ENV, "f" * 64)
        with pytest.raises(
            AuthoringToolBrokerError,
            match="invalid response",
        ):
            forward_request_from_env(
                {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
            )


def test_broker_exposes_static_candidate_check_with_host_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    (package / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    (package / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n"
        "def prepare(ctx):\n    pass\n"
        "def trial(ctx):\n    pass\n",
        encoding="utf-8",
    )
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        package_path=package,
        reference_root=reference,
        global_limits=lambda: {
            "validation": {"wall_seconds": 30.0, "memory_bytes": 1024},
            "runtime": {"wall_seconds": 10.0, "memory_bytes": 512},
        },
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        result = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 4))
        )

    assert result["status"] == "ok"
    assert result["validation_scope"] == "static"
    assert result["dynamic_validation"] == "deferred_to_frozen_host_pass"


def test_broker_keeps_session_candidate_notes_visible_across_fresh_db_scopes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        package_path=package,
        reference_root=reference,
        candidate_knowledge_baseline={},
    )
    candidate_path = "candidate/principles/checkpoints.md"

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        written = _payload(
            forward_request_from_env(
                _request(
                    "update_notes",
                    {
                        "path": candidate_path,
                        "content": "Checkpoint expensive nested work before advancing durable progress.",
                    },
                    5,
                )
            )
        )
        listed = _payload(
            forward_request_from_env(
                _request("list_knowledge", {"scope": "candidate"}, 6)
            )
        )
        read = _payload(
            forward_request_from_env(
                _request("read_knowledge", {"path": candidate_path}, 7)
            )
        )

    assert written["status"] == "ok"
    assert [item["path"] for item in listed["items"]] == [candidate_path]
    assert read["content"].startswith("Checkpoint expensive nested work")


def test_broker_client_requires_only_socket_and_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(BROKER_SOCKET_ENV, raising=False)
    monkeypatch.delenv(BROKER_TOKEN_ENV, raising=False)
    monkeypatch.setenv(
        "WEBARCHIVER_DATABASE_URL",
        "postgresql://must:not-be-used@database.invalid/archive",
    )

    with pytest.raises(AuthoringToolBrokerError, match="capability is unavailable"):
        forward_request_from_env(
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        )
