from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from threading import Event, current_thread
from types import SimpleNamespace

import pytest

from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.site_ai import agent_reference
from webarchiver.site_ai import authoring_tool_broker as broker_module
from webarchiver.site_ai import mcp_meta as mcp_meta_module
from webarchiver.site_ai import review_assets
from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.authoring_tool_broker import (
    FRESH_AUTHORING_CAPABILITY_PROFILE,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    forward_request_from_env,
)
from webarchiver.site_ai.authoring_audit_contract import (
    project_sealed_authoring_audit,
)
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
)
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.model_visibility import audit_model_visible_value
from webarchiver.site_ai.tool_catalog import AUTHORING_STAGE_NOTICE_POLICY


@pytest.fixture(autouse=True)
def _isolate_approved_knowledge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(review_assets, "scripts_root", lambda: tmp_path / "scripts")


def _request(
    name: str, arguments: dict[str, object], request_id: int
) -> dict[str, object]:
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


def _successful_stage_response() -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [{"type": "text", "text": json.dumps({"status": "ok"})}],
            "isError": False,
        },
    }


def _failed_stage_response() -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps({"status": "error", "error": "test_failure"}),
                }
            ],
            "isError": True,
        },
    }


def _assert_terminal_next_action(payload: dict[str, object]) -> None:
    assert payload["authoring_stage_terminal"] == {
        "stage": "terminal_required",
        "tool_calls_allowed": False,
        "next_action": "finish",
        "payload_json": "{}",
        "refuse_only_if": "known_reliability_gap",
    }
    assert audit_model_visible_value(payload)["passed"] is True


def _stage_test_broker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    existing_draft: bool = False,
    wall_time_limit_seconds: object = None,
    stage_clock: object = broker_module.time.monotonic,
    capability_profile: str = FRESH_AUTHORING_CAPABILITY_PROFILE,
    tool_call_limit: int = 160,
) -> tuple[AuthoringToolBroker, Path, list[str]]:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    if existing_draft:
        (package / "router.py").write_text(
            "def run(ctx, request):\n    return None\n",
            encoding="utf-8",
        )
        (package / "lifecycle.py").write_text(
            "LIMITS = {'validation': {}, 'runtime': {}}\n"
            "def prepare(ctx):\n    return None\n"
            "def trial(ctx):\n    return None\n",
            encoding="utf-8",
        )
    database_scopes: list[str] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        database_scopes.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        database_scopes.append("close")

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    return (
        AuthoringToolBroker(
            session_scope=sessions,
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            global_limits=lambda: {
                "validation": {"wall_seconds": 30.0, "memory_bytes": 1024},
                "runtime": {"wall_seconds": 10.0, "memory_bytes": 512},
            },
            tool_call_limit=tool_call_limit,
            wall_time_limit_seconds=wall_time_limit_seconds,  # type: ignore[arg-type]
            stage_clock=stage_clock,  # type: ignore[arg-type]
            usage_binding="stage-budget-test",
            capability_profile=capability_profile,
        ),
        package,
        database_scopes,
    )


def test_validation_revision_profile_lists_only_five_tools_and_rejects_hidden_calls_before_host_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    database_scopes: list[str] = []
    stage_calls: list[object] = []
    executor_contexts: list[object] = []
    executor_calls: list[tuple[str, dict[str, object]]] = []

    @contextmanager
    def sessions():
        database_scopes.append("open")
        yield SimpleNamespace()
        database_scopes.append("close")

    real_stage_tool = broker_module._authoring_stage_tool

    def record_stage_tool(request: object) -> object:
        stage_calls.append(request)
        return real_stage_tool(request)

    def build_executor(context: object):
        if hasattr(context, "apex_domain_id"):
            executor_contexts.append(context)

        def execute(
            name: str,
            arguments: dict[str, object],
        ) -> dict[str, object]:
            executor_calls.append((name, dict(arguments)))
            return {"status": "ok"}

        return execute

    monkeypatch.setattr(broker_module, "_authoring_stage_tool", record_stage_tool)
    monkeypatch.setattr(
        mcp_meta_module,
        "build_site_ai_tool_executor",
        build_executor,
    )
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    assert broker._stage_limit == broker._tool_call_limit

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listing = forward_request_from_env(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {},
            }
        )
        assert listing is not None
        result = listing["result"]
        assert isinstance(result, dict)
        tools = result["tools"]
        assert isinstance(tools, list)
        assert [tool["name"] for tool in tools] == [
            "list_draft_files",
            "read_draft_files",
            "patch_draft_files",
            "validate_candidate",
            "fetch_live_url",
        ]

        hidden_requests = (
            _request("read_notes", {}, 2),
            _request("list_tools", {}, 3),
            _request(
                "call_tool",
                {"name": "fetch_live_url", "arguments": {"url": "https://x"}},
                4,
            ),
        )
        payloads = [
            _payload(forward_request_from_env(request)) for request in hidden_requests
        ]

    assert payloads == [
        {
            "status": "error",
            "error": "tool_not_allowed_in_validation_revision",
            "tool": "read_notes",
        },
        {
            "status": "error",
            "error": "tool_not_allowed_in_validation_revision",
            "tool": "list_tools",
        },
        {
            "status": "error",
            "error": "tool_not_allowed_in_validation_revision",
            "tool": "call_tool",
        },
    ]
    assert stage_calls == list(hidden_requests)
    assert database_scopes == []
    assert executor_contexts == []
    assert executor_calls == []
    usage = broker.usage_snapshot()
    assert usage["accepted_tool_calls"] == 3
    assert usage["failed_tool_calls"] == 3


def test_whitespace_validate_is_hidden_ordinary_failure_with_projectable_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        hidden = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 1))
        )

    assert hidden == {
        "status": "error",
        "error": "tool_not_allowed_in_fresh_authoring",
        "tool": "validate_candidate ",
    }
    assert database_scopes == []
    audit = broker.audit_snapshot()
    assert audit["events"] == [
        {
            "sequence": 1,
            "tool_name": "unknown",
            "operation": "generic",
            "failed": True,
            "reason_code": "tool_not_allowed",
        }
    ]
    assert audit["closure"]["state"] == "open"
    assert audit["closure"]["events"] == []
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_whitespace_validate_at_count_validation_boundary_has_no_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 71):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        whitespace = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 71))
        )
        assert broker.audit_snapshot()["closure"]["events"] == []
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 72))
        )

    assert whitespace["stage"] == "validation_required"
    assert validated["status"] == "ok"
    _assert_terminal_next_action(validated)
    assert database_scopes.count("open") == 71
    audit = broker.audit_snapshot()
    assert audit["events"][70] == {
        "sequence": 71,
        "tool_name": "unknown",
        "operation": "generic",
        "failed": True,
        "reason_code": "authoring_stage_validation_required",
    }
    assert [event["sequence"] for event in audit["closure"]["events"]] == [72]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_validation_revision_rejects_second_live_fetch_before_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor_calls: list[tuple[str, dict[str, object]]] = []

    def build_executor(_context: object):
        def execute(
            name: str,
            arguments: dict[str, object],
        ) -> dict[str, object]:
            executor_calls.append((name, dict(arguments)))
            return {"status": "ok"}

        return execute

    monkeypatch.setattr(
        mcp_meta_module,
        "build_site_ai_tool_executor",
        build_executor,
    )
    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        first = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {"url": "https://example.test/first"},
                    1,
                )
            )
        )
        second = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {"url": "https://example.test/second"},
                    2,
                )
            )
        )

    assert first == {"status": "ok"}
    assert second == {
        "status": "error",
        "error": "validation_live_evidence_budget_exhausted",
        "tool": "fetch_live_url",
    }
    assert executor_calls == [("fetch_live_url", {"url": "https://example.test/first"})]
    assert database_scopes == ["open", "close", "open", "close"]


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
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=3,
        usage_binding="job-7-generation-1",
    )
    with pytest.raises(AuthoringToolBrokerError, match="usage is unavailable"):
        broker.usage_snapshot()

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert set(capability.environment()) == {
            BROKER_SOCKET_ENV,
            BROKER_TOKEN_ENV,
        }
        capability_token = capability.token

        ping = forward_request_from_env(
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        )
        assert ping == {"jsonrpc": "2.0", "id": 1, "result": {}}
        assert events == []
        assert broker.usage_snapshot()["accepted_tool_calls"] == 0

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
        live_usage = broker.usage_snapshot()
        assert live_usage["state"] == "active"
        assert live_usage["accepted_tool_calls"] == 3
        assert live_usage["completed_tool_calls"] == 3
        assert live_usage["in_flight_tool_calls"] == 0
        assert live_usage["exhausted"] is True

    assert not socket_path.exists()
    assert (package / "nested" / "value.txt").read_text() == "two"
    sealed_usage = broker.usage_snapshot()
    assert set(sealed_usage) == {
        "profile",
        "ledger_id",
        "usage_binding",
        "state",
        "limit",
        "attempted_tool_calls",
        "accepted_tool_calls",
        "completed_tool_calls",
        "failed_tool_calls",
        "in_flight_tool_calls",
        "rejected_tool_calls",
        "response_delivery_failures",
        "exhausted",
    }
    expected_usage = {
        "profile": broker_module.AUTHORING_TOOL_USAGE_PROFILE,
        "usage_binding": "job-7-generation-1",
        "state": "sealed",
        "limit": 3,
        "attempted_tool_calls": 3,
        "accepted_tool_calls": 3,
        "completed_tool_calls": 3,
        "failed_tool_calls": 0,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": 0,
        "response_delivery_failures": 0,
        "exhausted": True,
    }
    assert {name: sealed_usage[name] for name in expected_usage} == expected_usage
    encoded_usage = json.dumps(sealed_usage, sort_keys=True)
    assert capability_token not in encoded_usage
    assert str(socket_path) not in encoded_usage


def test_broker_audit_distinguishes_patch_recovery_reasons_without_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    source = (package / "router.py").read_bytes()
    digest = sha256(source).hexdigest()
    private_path = "/outside/private-candidate.py"
    private_old = "PRIVATE_OLD_SOURCE_SENTINEL"
    private_new = "PRIVATE_NEW_SOURCE_SENTINEL"

    with pytest.raises(AuthoringToolBrokerError, match="audit is unavailable"):
        broker.audit_snapshot()
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        invalid = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "private_path": private_path,
                        "private_old": private_old,
                        "private_new": private_new,
                    },
                    1,
                )
            )
        )
        assert invalid["error"] == "invalid_tool_arguments"
        digest_conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": "0" * 64,
                                "replacements": [
                                    {"old": private_old, "new": private_new}
                                ],
                            }
                        ]
                    },
                    2,
                )
            )
        )
        assert digest_conflict["reason_code"] == "digest_mismatch"
        cardinality_conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": digest,
                                "replacements": [
                                    {"old": private_old, "new": private_new}
                                ],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert cardinality_conflict["reason_code"] == "replacement_cardinality_mismatch"
        assert cardinality_conflict["replacement_index"] == 0
        assert cardinality_conflict["match_count"] == 0
        assert "read_draft_files line or Python-symbol context" in str(
            cardinality_conflict["recovery"]
        )
        assert "do not retry the unchanged call" in str(
            cardinality_conflict["recovery"]
        )
        noop = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": digest,
                                "replacements": [
                                    {"old": private_old, "new": private_old}
                                ],
                            }
                        ]
                    },
                    4,
                )
            )
        )
        assert noop["error"] == "invalid_tool_arguments"
        assert "$.files[0].replacements[0]" in str(noop["message"])
        assert noop["recovery"] == (
            "Remove this no-op replacement; do not retry it unchanged."
        )
        live_audit = broker.audit_snapshot()
        assert live_audit["state"] == "active"

    audit = broker.audit_snapshot()
    assert audit["state"] == "sealed"
    assert audit["events"] == [
        {
            "sequence": 1,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "invalid_tool_arguments",
        },
        {
            "sequence": 2,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "digest_mismatch",
        },
        {
            "sequence": 3,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "replacement_cardinality_mismatch",
        },
        {
            "sequence": 4,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "invalid_tool_arguments",
        },
    ]
    model_responses = json.dumps(
        {"cardinality": cardinality_conflict, "noop": noop},
        ensure_ascii=False,
        sort_keys=True,
    )
    for forbidden in (private_path, private_old, private_new, str(package.resolve())):
        assert forbidden not in model_responses
    rendered = json.dumps(audit, ensure_ascii=False, sort_keys=True)
    for forbidden in (
        private_path,
        private_old,
        private_new,
        str(package.resolve()),
        source.decode("utf-8"),
    ):
        assert forbidden not in rendered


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
    context_reference_digests: list[str | None] = []
    context_approved_snapshots: list[object] = []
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
        context_reference_digests.append(kwargs["reference_sha256"])
        context_approved_snapshots.append(kwargs["approved_knowledge_snapshot"])
        return real_context(**kwargs)

    class Throttle:
        def reserve(self, *_args, **_kwargs):
            return SimpleNamespace(
                allowed=True,
                retry_after_seconds=0.0,
                cost=1,
            )

    body = "0123456789continuation"
    reference_sha256 = "a" * 64
    header_value_canary = "broker-wire-header-value-must-not-leak"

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
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        reference_sha256=reference_sha256,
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
                        "request_headers": {"Referer": header_value_canary},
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
        assert context_reference_digests[:2] == [
            reference_sha256,
            reference_sha256,
        ]
        assert context_approved_snapshots[0] is context_approved_snapshots[1]
        first_lifetime_cache = context_caches[0]
        assert first["response_handle"] in first_lifetime_cache

    assert first_lifetime_cache == {}
    assert events == ["open", "close", "open", "close"]
    first_usage = broker.usage_snapshot()
    assert first_usage["state"] == "sealed"
    assert first_usage["accepted_tool_calls"] == 2
    first_audit = broker.audit_snapshot()
    assert first_audit["events"][0]["request_header_names"] == ["referer"]
    assert "request_header_names" not in first_audit["events"][1]
    assert header_value_canary not in json.dumps(first_audit, sort_keys=True)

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

        assert expired["status"] == "error"
        assert expired["error"] == "unknown_response_handle"
        assert "8 most recently created textual response handles" in expired["recovery"]
        assert "Do not guess or retry this handle" in expired["recovery"]
        assert first["response_handle"] not in repr(expired)
        assert context_caches[2] is not first_lifetime_cache
        assert context_approved_snapshots[2] is context_approved_snapshots[0]
        second_lifetime_cache = context_caches[2]

    assert second_lifetime_cache == {}
    assert network_calls == ["https://example.test/entry"]
    second_usage = broker.usage_snapshot()
    assert second_usage["state"] == "sealed"
    assert second_usage["accepted_tool_calls"] == 1
    assert second_usage["ledger_id"] != first_usage["ledger_id"]


def test_broker_charges_failures_and_rejects_before_dispatch_at_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)
    database_scopes: list[str] = []

    @contextmanager
    def sessions():
        database_scopes.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        database_scopes.append("close")

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=3,
        usage_binding="failure-budget",
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)

        invalid = forward_request_from_env(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": [],
            }
        )
        assert invalid is not None
        assert invalid["error"]["code"] == -32602

        unknown = _payload(forward_request_from_env(_request("not_a_real_tool", {}, 2)))
        assert unknown["status"] == "error"

        dispatch_calls = 0

        def fail_dispatch(
            _request_value: object,
            *,
            live_response_cache: dict[str, object],
        ) -> None:
            nonlocal dispatch_calls
            assert isinstance(live_response_cache, dict)
            dispatch_calls += 1
            raise RuntimeError("synthetic host dispatch failure")

        monkeypatch.setattr(broker, "_dispatch", fail_dispatch)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(_request("read_draft_files", {}, 3))

        rejected = _payload(
            forward_request_from_env(_request("read_draft_files", {}, 4))
        )
        assert rejected == {
            "status": "error",
            "error": "authoring_tool_budget_exhausted",
        }
        assert dispatch_calls == 1
        assert database_scopes == ["open", "close"]
        live = broker.usage_snapshot()
        expected_live = {
            "state": "active",
            "attempted_tool_calls": 4,
            "accepted_tool_calls": 3,
            "completed_tool_calls": 3,
            "failed_tool_calls": 3,
            "in_flight_tool_calls": 0,
            "rejected_tool_calls": 1,
            "response_delivery_failures": 0,
            "exhausted": True,
        }
        assert {name: live[name] for name in expected_live} == expected_live

    sealed = broker.usage_snapshot()
    assert sealed["state"] == "sealed"
    assert sealed["accepted_tool_calls"] == sealed["completed_tool_calls"] == 3


@pytest.mark.parametrize(
    "wall_time_limit",
    (True, 0, -1, "100", float("nan"), float("inf"), float("-inf")),
)
def test_stage_budget_rejects_invalid_wall_time_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wall_time_limit: object,
) -> None:
    with pytest.raises(ValueError, match="wall_time_limit_seconds"):
        _stage_test_broker(
            tmp_path,
            monkeypatch,
            wall_time_limit_seconds=wall_time_limit,
        )


def test_stage_budget_rejects_non_callable_clock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TypeError, match="stage_clock must be callable"):
        _stage_test_broker(
            tmp_path,
            monkeypatch,
            stage_clock=object(),
        )


def test_wall_stage_guard_enters_draft_lane_at_exact_twenty_percent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 19.999
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 1)))["status"]
            == "ok"
        )
        dispatched_scopes = list(database_scopes)

        now[0] = 20.0
        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 2)))
        assert blocked["error"] == broker_module._STAGE_BUDGET_ERROR
        assert blocked["stage"] == "draft_required"
        assert database_scopes == dispatched_scopes
        assert list(package.iterdir()) == []
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 2
        assert usage["completed_tool_calls"] == 2
        assert usage["failed_tool_calls"] == 1
        assert usage["rejected_tool_calls"] == 0


def test_wall_stage_guard_closes_broad_discovery_at_exact_thirty_five_percent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 34.999
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 1)))["status"]
            == "ok"
        )
        dispatched_scopes = list(database_scopes)

        now[0] = 35.0
        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 2)))
        assert blocked["error"] == broker_module._STAGE_BUDGET_ERROR
        assert blocked["stage"] == "broad_discovery_closed"
        assert "not authoring_stage_notice" in blocked["message"]
        assert "does not limit candidate mutations" in blocked["message"]
        assert database_scopes == dispatched_scopes

        closure = _payload(
            forward_request_from_env(
                _request("read_generation_guide", {"topic": "package"}, 3)
            )
        )
        assert closure["status"] == "ok"
        assert database_scopes == [*dispatched_scopes, "open", "close"]
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 3
        assert usage["completed_tool_calls"] == 3
        assert usage["failed_tool_calls"] == 1


def test_exploration_cadence_requires_successful_draft_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(tmp_path, monkeypatch)
    real_dispatch = broker._dispatch

    def dispatch_with_empty_codec(
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, object] | None:
        params = request.get("params") if isinstance(request, dict) else None
        if isinstance(params, dict) and params.get("name") == "induce_page_codec":
            return {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"status": "ok"}),
                        }
                    ]
                },
            }
        return real_dispatch(
            request,
            live_response_cache=live_response_cache,
        )

    monkeypatch.setattr(broker, "_dispatch", dispatch_with_empty_codec)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        skeleton = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def run(ctx, request):\n    return None\n",
                            },
                            {
                                "path": "lifecycle.py",
                                "content": (
                                    "LIMITS = {'validation': {}, 'runtime': {}}\n"
                                    "def prepare(ctx):\n    return None\n"
                                    "def trial(ctx):\n    return None\n"
                                ),
                            },
                        ]
                    },
                    1,
                )
            )
        )
        assert skeleton["status"] == "ok"
        for request_id in range(2, 12):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 12)))
        assert blocked["stage"] == "progress_required"
        dispatched_before_progress = list(database_scopes)

        no_op_write = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": (
                                    "def run(ctx, request):\n" "    return None\n"
                                ),
                                "expected_sha256": sha256(
                                    (
                                        "def run(ctx, request):\n" "    return None\n"
                                    ).encode()
                                ).hexdigest(),
                            }
                        ]
                    },
                    13,
                )
            )
        )
        assert no_op_write["status"] == "ok"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 14)))["stage"]
            == "progress_required"
        )

        empty_codec = _payload(
            forward_request_from_env(_request("induce_page_codec", {}, 15))
        )
        assert empty_codec["status"] == "ok"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 16)))["stage"]
            == "progress_required"
        )

        progressed = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "engine.py",
                                "content": "VALUE = 1\n",
                            }
                        ]
                    },
                    17,
                )
            )
        )
        assert progressed["status"] == "ok"
        assert (package / "engine.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 18)))["status"]
            == "ok"
        )
        assert len(database_scopes) == len(dispatched_before_progress) + 6


def test_exploration_cadence_counts_a_hidden_failure_as_tenth_non_draft_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 10):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )
        hidden = _payload(
            forward_request_from_env(_request("removed_hidden_tool", {}, 10))
        )
        assert hidden["error"] == "tool_not_allowed_in_fresh_authoring"
        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 11)))

    assert blocked["stage"] == "progress_required"
    assert database_scopes.count("open") == 9
    assert broker.usage_snapshot()["failed_tool_calls"] == 2
    assert [
        event["reason_code"] for event in broker.audit_snapshot()["events"][-2:]
    ] == ["tool_not_allowed", "authoring_stage_progress_required"]


def test_fifty_percent_lane_locks_immediately_after_validation_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 49.999
        assert (
            _payload(
                forward_request_from_env(
                    _request("read_generation_guide", {"topic": "package"}, 1)
                )
            )["status"]
            == "ok"
        )
        dispatched_scopes = list(database_scopes)

        now[0] = 50.0
        blocked_closure = _payload(
            forward_request_from_env(
                _request("read_generation_guide", {"topic": "package"}, 2)
            )
        )
        assert blocked_closure["error"] == broker_module._STAGE_BUDGET_ERROR
        assert blocked_closure["stage"] == "finish_required"
        assert database_scopes == dispatched_scopes

        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 3)))
        assert [item["path"] for item in listed["items"]] == [
            "lifecycle.py",
            "router.py",
        ]
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 4))
        )
        assert validated["status"] == "ok"
        assert validated["validation_scope"] == "static"

        router = next(item for item in listed["items"] if item["path"] == "router.py")
        dispatched_at_terminal = list(database_scopes)
        terminal_calls = (
            ("read_notes", {}),
            ("list_draft_files", {}),
            ("validate_candidate", {}),
            (
                "patch_draft_files",
                {
                    "files": [
                        {
                            "path": "router.py",
                            "expected_sha256": router["sha256"],
                            "replacements": [
                                {
                                    "old": "    return None\n",
                                    "new": "    return {'status': 'ok'}\n",
                                }
                            ],
                        }
                    ]
                },
            ),
        )
        for request_id, (name, arguments) in enumerate(terminal_calls, start=5):
            blocked = _payload(
                forward_request_from_env(_request(name, arguments, request_id))
            )
            assert blocked["error"] == broker_module._STAGE_BUDGET_ERROR
            assert blocked["stage"] == "terminal_required"
            assert "passed static validation and is sealed" in blocked["message"]
            assert "made no candidate byte change" in blocked["message"]
            assert "Return action=finish" in blocked["message"]
            assert "never refuse merely" in blocked["message"]

        assert database_scopes == dispatched_at_terminal
        assert "{'status': 'ok'}" not in (package / "router.py").read_text(
            encoding="utf-8"
        )
        usage = broker.usage_snapshot()
        expected_calls = 4 + len(terminal_calls)
        expected_failures = 1 + len(terminal_calls)
        assert usage["accepted_tool_calls"] == expected_calls
        assert usage["completed_tool_calls"] == expected_calls
        assert usage["failed_tool_calls"] == expected_failures
        assert usage["rejected_tool_calls"] == 0

    closure_audit = broker.audit_snapshot()["closure"]
    assert closure_audit == {
        "profile": "webarchiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": "terminal_only",
        "events": [
            {
                "sequence": 4,
                "transition": "first_validation_succeeded",
                "candidate_digest": validated["digest"],
            }
        ],
    }


def test_wall_validation_lane_starts_at_seventy_and_ends_at_eighty_percent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 69.999
        assert (
            _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))[
                "status"
            ]
            == "ok"
        )

        now[0] = 70.0
        blocked = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 2))
        )
        assert blocked["stage"] == "validation_required"
        dispatched_before_validation = list(database_scopes)

        now[0] = 80.0
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )
        assert validated["status"] == "ok"
        assert len(database_scopes) == len(dispatched_before_validation) + 2

        terminal = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 4))
        )
        assert terminal["stage"] == "terminal_required"


def test_stage_notice_helper_preserves_payload_result_and_is_error() -> None:
    original_payload = {
        "status": "ok",
        "items": [{"kind": "kept", "value": None}],
    }
    response = {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(original_payload),
                    "annotations": {"audience": ["assistant"]},
                }
            ],
            "isError": False,
            "structuredContent": {"preserved": True},
        },
    }

    noticed = broker_module._with_authoring_stage_notice(response)

    assert noticed is not response
    assert _payload(response) == original_payload
    assert isinstance(noticed, dict)
    noticed_result = noticed["result"]
    assert isinstance(noticed_result, dict)
    assert noticed_result["isError"] is False
    assert noticed_result["structuredContent"] == {"preserved": True}
    noticed_content = noticed_result["content"]
    assert isinstance(noticed_content, list)
    assert noticed_content[0]["annotations"] == {"audience": ["assistant"]}
    noticed_payload = _payload(noticed)
    assert next(iter(noticed_payload)) == "authoring_stage_notice"
    notice = noticed_payload.pop("authoring_stage_notice")
    assert noticed_payload == original_payload
    assert notice == broker_module._AUTHORING_STAGE_NOTICE
    assert notice == AUTHORING_STAGE_NOTICE_POLICY
    assert not any(character.isdigit() for character in notice)
    assert "example.test" not in notice
    assert "http" not in notice.casefold()


def test_progress_cadence_precedes_broad_discovery_closure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 31):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        for request_id in range(31, 41):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        progress = _payload(forward_request_from_env(_request("read_notes", {}, 41)))
        assert progress["stage"] == "progress_required"
        assert "candidate draft mutation" in progress["message"]

        router = package / "router.py"
        source = router.read_bytes()
        mutated = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(source).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return None\n",
                                        "new": "    return {'status': 'ok'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    42,
                )
            )
        )
        assert mutated["status"] == "ok"

        broad = _payload(forward_request_from_env(_request("read_notes", {}, 43)))
        assert broad["stage"] == "broad_discovery_closed"
        guide = _payload(
            forward_request_from_env(
                _request("read_generation_guide", {"topic": "package"}, 44)
            )
        )
        assert guide["status"] == "ok"


def test_count_stage_notice_uses_capped_envelope_and_emits_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=160,
    )
    assert broker._tool_call_limit == 160
    assert broker._stage_limit == broker_module._AUTHORING_STAGE_MAX_CALLS == 100

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 61):
            payload = _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )
            assert "authoring_stage_notice" not in payload
        first_notice = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 61))
        )
        later_success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 62))
        )

    assert first_notice["authoring_stage_notice"] == (
        broker_module._AUTHORING_STAGE_NOTICE
    )
    assert "authoring_stage_notice" not in later_success


def test_count_stage_leaves_notice_read_patch_validate_runway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=160,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 61):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        noticed = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "line": 1}]},
                    61,
                )
            )
        )
        assert noticed["authoring_stage_notice"] == (
            broker_module._AUTHORING_STAGE_NOTICE
        )
        for request_id in range(62, 65):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        oversized = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "offset": 0,
                                "max_chars": 16_000,
                            },
                            {
                                "path": "lifecycle.py",
                                "offset": 0,
                                "max_chars": 16_000,
                            },
                        ]
                    },
                    65,
                )
            )
        )
        assert oversized["status"] == "error"
        assert oversized["message"] == (
            "draft content exceeds the aggregate character limit"
        )

        corrected = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "line": 1}]},
                    66,
                )
            )
        )
        assert corrected["status"] == "ok"

        router = package / "router.py"
        source = router.read_bytes()
        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(source).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return None\n",
                                        "new": "    return {'status': 'ok'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    67,
                )
            )
        )
        assert patched["status"] == "ok"

        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 68))
        )
        assert validated["status"] == "ok"

    audit = broker.audit_snapshot()
    assert audit["events"][64]["reason_code"] == "tool_error"
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"][0]["sequence"] == 68


def test_notice_carrier_mutation_does_not_block_one_further_patch_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=160,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 61):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        router = package / "router.py"
        original = router.read_bytes()
        carrier = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(original).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return None\n",
                                        "new": "    return {'status': 'carrier'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    61,
                )
            )
        )
        assert carrier["authoring_stage_notice"] == AUTHORING_STAGE_NOTICE_POLICY

        after_carrier = router.read_bytes()
        further = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(after_carrier).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return {'status': 'carrier'}\n",
                                        "new": "    return {'status': 'complete'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    62,
                )
            )
        )
        assert further["status"] == "ok"
        assert "authoring_stage_notice" not in further

        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 63))
        )
        assert validated["status"] == "ok"

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"][60:63]] == [
        "ok",
        "ok",
        "ok",
    ]
    assert audit["closure"]["events"][0]["sequence"] == 63


def test_minimum_count_envelope_emits_notice_before_validation_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=12,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 8):
            payload = _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )
            assert "authoring_stage_notice" not in payload
        noticed = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 8))
        )
        assert noticed["authoring_stage_notice"] == (
            broker_module._AUTHORING_STAGE_NOTICE
        )
        validation_due = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 9))
        )
        assert validation_due["stage"] == "validation_required"
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 10))
        )
        assert validated["status"] == "ok"


def test_wall_stage_notice_delays_after_failure_then_emits_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 59.999
        before = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        assert "authoring_stage_notice" not in before

        now[0] = 60.0
        failed_response = forward_request_from_env(
            _request("write_draft_files", {"files": []}, 2)
        )
        failed = _payload(failed_response)
        assert failed["error"] == "invalid_tool_arguments"
        assert "authoring_stage_notice" not in failed
        assert failed_response is not None
        failed_result = failed_response["result"]
        assert isinstance(failed_result, dict)
        assert failed_result["isError"] is True

        first_success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 3))
        )
        second_success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 4))
        )

    assert first_success["authoring_stage_notice"] == (
        broker_module._AUTHORING_STAGE_NOTICE
    )
    assert "authoring_stage_notice" not in second_success


def test_hidden_failure_does_not_consume_wall_stage_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    router_before = (package / "router.py").read_bytes()

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 60.0
        hidden = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def run(ctx, request):\n    return {'bad': True}\n",
                            }
                        ]
                    },
                    1,
                )
            )
        )
        success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 2))
        )

    assert hidden["error"] == "tool_not_allowed_in_validation_revision"
    assert "authoring_stage_notice" not in hidden
    assert success["authoring_stage_notice"] == broker_module._AUTHORING_STAGE_NOTICE
    assert (package / "router.py").read_bytes() == router_before
    assert database_scopes == ["open", "close"]
    assert [event["reason_code"] for event in broker.audit_snapshot()["events"]] == [
        "tool_not_allowed",
        "ok",
    ]


def test_parallel_wall_stage_successes_emit_one_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 60.0

        def invoke(request_id: int) -> dict[str, object]:
            return _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )

        with ThreadPoolExecutor(max_workers=8) as executor:
            payloads = list(executor.map(invoke, range(1, 9)))

    assert sum("authoring_stage_notice" in payload for payload in payloads) == 1
    assert all(payload["status"] == "ok" for payload in payloads)


def test_wall_terminal_boundary_blocks_whitespace_validate_and_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 80.0
        terminal = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 1))
        )
        too_late = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )

    assert terminal["stage"] == "terminal_required"
    assert too_late["stage"] == "terminal_required"
    assert database_scopes == []
    assert broker.audit_snapshot()["closure"]["state"] == "terminal_only"
    assert [event["reason_code"] for event in broker.audit_snapshot()["events"]] == [
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]
    assert broker.audit_snapshot()["closure"]["events"] == []
    assert (
        project_sealed_authoring_audit(
            broker.audit_snapshot(),
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_wall_validation_failure_allows_one_changed_repair_and_one_revalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    first_invalid = "def run(ctx, request):\n    return (\n"
    second_invalid = "def run(ctx, request):\n    return [\n"
    (package / "router.py").write_text(first_invalid, encoding="utf-8")
    before_repair_digest = broker_module._capture_closure_tree(package).digest

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 69.999
        assert (
            _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))[
                "status"
            ]
            == "ok"
        )

        now[0] = 70.0
        assert (
            _payload(forward_request_from_env(_request("list_draft_files", {}, 2)))[
                "stage"
            ]
            == "validation_required"
        )
        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )
        assert first_validation["error"] == "validation_failed"
        assert "authoring_stage_terminal" not in first_validation
        dispatched_after_failure = list(database_scopes)

        repeated_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 4))
        )
        assert repeated_validation["stage"] == "repair_required"
        assert database_scopes == dispatched_after_failure

        repaired = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": second_invalid,
                                "expected_sha256": sha256(
                                    first_invalid.encode()
                                ).hexdigest(),
                            }
                        ]
                    },
                    5,
                )
            )
        )
        assert repaired["status"] == "ok"
        after_repair_digest = broker_module._capture_closure_tree(package).digest
        dispatched_after_repair = list(database_scopes)

        intervening_read = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 6))
        )
        assert intervening_read["stage"] == "revalidation_required"
        assert database_scopes == dispatched_after_repair

        second_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 7))
        )
        assert second_validation["error"] == "validation_failed"
        dispatched_after_revalidation = list(database_scopes)
        terminal = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 8))
        )
        assert terminal["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_revalidation

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"]] == [
        "ok",
        "authoring_stage_validation_required",
        "tool_error",
        "authoring_stage_repair_required",
        "ok",
        "authoring_stage_revalidation_required",
        "tool_error",
        "authoring_stage_terminal_required",
    ]
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"] == [
        {
            "sequence": 3,
            "transition": "repairable_static_validation_failed",
        },
        {
            "sequence": 5,
            "transition": "repair_mutation_succeeded",
            "before_digest": before_repair_digest,
            "after_digest": after_repair_digest,
            "changed_file_count": 1,
        },
        {
            "sequence": 7,
            "transition": "repair_revalidation_failed",
        },
    ]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_non_static_validation_failure_does_not_open_repair_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    monkeypatch.setattr(broker, "_global_limits", lambda: None)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 70.0
        validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validation["error"] == "validation_unavailable"
        assert validation["issues"][0]["stage"] == "configuration"
        dispatched = list(database_scopes)

        blocked = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def run(ctx, request):\n    return {}\n",
                                "expected_sha256": sha256(
                                    (package / "router.py").read_bytes()
                                ).hexdigest(),
                            }
                        ]
                    },
                    2,
                )
            )
        )
        assert blocked["stage"] == "terminal_required"
        assert "passed static validation" not in blocked["message"]
        assert "sealed candidate" not in blocked["message"]
        assert database_scopes == dispatched

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"]] == [
        "tool_error",
        "authoring_stage_terminal_required",
    ]
    assert audit["closure"]["state"] == "terminal_only"


def test_count_validation_failure_repair_success_locks_after_one_revalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    (package / "router.py").write_text(
        "def run(ctx, request):\n    return (\n",
        encoding="utf-8",
    )
    before_repair_digest = broker_module._capture_closure_tree(package).digest

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 66):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 66))
        )
        assert first_validation["error"] == "validation_failed"
        repaired = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": (
                                    "def run(ctx, request):\n" "    return None\n"
                                ),
                                "expected_sha256": sha256(
                                    (
                                        "def run(ctx, request):\n" "    return (\n"
                                    ).encode()
                                ).hexdigest(),
                            }
                        ]
                    },
                    67,
                )
            )
        )
        assert repaired["status"] == "ok"
        revalidated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 68))
        )
        assert revalidated["status"] == "ok"
        _assert_terminal_next_action(revalidated)
        dispatched_after_revalidation = list(database_scopes)
        terminal = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 69))
        )
        assert terminal["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_revalidation

    audit = broker.audit_snapshot()
    assert audit["events"][65]["reason_code"] == "tool_error"
    assert audit["events"][68]["reason_code"] == ("authoring_stage_terminal_required")
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"] == [
        {
            "sequence": 66,
            "transition": "repairable_static_validation_failed",
        },
        {
            "sequence": 67,
            "transition": "repair_mutation_succeeded",
            "before_digest": before_repair_digest,
            "after_digest": revalidated["digest"],
            "changed_file_count": 1,
        },
        {
            "sequence": 68,
            "transition": "repair_revalidation_succeeded",
            "candidate_digest": revalidated["digest"],
        },
    ]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_disallowed_mutation_during_repair_exhausts_lane_without_dispatch_or_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    (package / "router.py").write_text(
        "def run(ctx, request):\n    return (\n",
        encoding="utf-8",
    )
    captures: list[Path] = []
    capture_closure_tree = broker_module._capture_closure_tree

    def record_capture(path: Path) -> object:
        captures.append(path)
        return capture_closure_tree(path)

    monkeypatch.setattr(broker_module, "_capture_closure_tree", record_capture)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validation["error"] == "validation_failed"
        captures_before_rejected_mutation = list(captures)
        rejected_mutation = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def run(ctx, request):\n    return None\n",
                            }
                        ]
                    },
                    2,
                )
            )
        )
        too_late = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )

    assert rejected_mutation["stage"] == "terminal_required"
    assert "single reserved repair mutation failed" in rejected_mutation["message"]
    assert too_late["stage"] == "terminal_required"
    assert captures == captures_before_rejected_mutation
    assert database_scopes == ["open", "close"]
    closure = broker.audit_snapshot()["closure"]
    assert closure["state"] == "terminal_only"
    assert [event["transition"] for event in closure["events"]] == [
        "repairable_static_validation_failed",
        "repair_mutation_failed",
    ]
    assert [event["reason_code"] for event in broker.audit_snapshot()["events"]] == [
        "tool_error",
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]


def test_whitespace_mutations_do_not_consume_repair_before_exact_patch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    invalid = "def run(ctx, request):\n    return (\n"
    (package / "router.py").write_text(invalid, encoding="utf-8")

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validation["error"] == "validation_failed"
        whitespace_write = _payload(
            forward_request_from_env(_request("write_draft_files ", {"files": []}, 2))
        )
        whitespace_patch = _payload(
            forward_request_from_env(_request("patch_draft_files ", {"files": []}, 3))
        )
        assert (package / "router.py").read_text(encoding="utf-8") == invalid
        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(invalid.encode()).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return (\n",
                                        "new": "    return None\n",
                                    }
                                ],
                            }
                        ]
                    },
                    4,
                )
            )
        )
        revalidated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 5))
        )

    assert whitespace_write["stage"] == "repair_required"
    assert whitespace_patch["stage"] == "repair_required"
    assert patched["status"] == "ok"
    assert revalidated["status"] == "ok"
    assert database_scopes.count("open") == 3
    audit = broker.audit_snapshot()
    assert [event["tool_name"] for event in audit["events"]] == [
        "validate_candidate",
        "unknown",
        "unknown",
        "patch_draft_files",
        "validate_candidate",
    ]
    assert [event["reason_code"] for event in audit["events"]] == [
        "tool_error",
        "authoring_stage_repair_required",
        "authoring_stage_repair_required",
        "ok",
        "ok",
    ]
    assert [event["sequence"] for event in audit["closure"]["events"]] == [
        1,
        4,
        5,
    ]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


@pytest.mark.parametrize(
    ("repair_kind", "message_fragment"),
    (
        ("no_op", "did not change"),
        ("tool_failure", "mutation failed"),
    ),
)
def test_validation_repair_failed_or_no_op_write_consumes_single_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    repair_kind: str,
    message_fragment: str,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    invalid = "def run(ctx, request):\n    return (\n"
    (package / "router.py").write_text(invalid, encoding="utf-8")

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 70.0
        failed = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert failed["error"] == "validation_failed"
        repair_file: dict[str, object] = {
            "path": "router.py",
            "content": invalid,
        }
        if repair_kind == "no_op":
            repair_file["expected_sha256"] = sha256(invalid.encode()).hexdigest()
        repair = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {"files": [repair_file]},
                    2,
                )
            )
        )
        assert repair["stage"] == "terminal_required"
        assert message_fragment in repair["message"]
        dispatched_after_repair = list(database_scopes)
        blocked = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )
        assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_repair

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"]] == [
        "tool_error",
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]
    assert audit["closure"]["state"] == "terminal_only"
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_successful_validation_blocks_conflict_recovery_without_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    old_source = (package / "router.py").read_text(encoding="utf-8")
    replacement = "    return {'status': 'closed'}\n"

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        router = next(item for item in listed["items"] if item["path"] == "router.py")
        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )
        assert first_validation["status"] == "ok"
        dispatched = list(database_scopes)
        conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": router["sha256"],
                                "replacements": [
                                    {
                                        "old": "PRIVATE_NONMATCHING_SENTINEL",
                                        "new": replacement,
                                    }
                                ],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert conflict["stage"] == "terminal_required"
        for request_id, (name, arguments) in enumerate(
            (
                (
                    "read_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "symbol": "run",
                                "context_lines": 1,
                            }
                        ]
                    },
                ),
                (
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": router["sha256"],
                                "replacements": [
                                    {
                                        "old": "    return None\n",
                                        "new": replacement,
                                    }
                                ],
                            }
                        ]
                    },
                ),
                ("validate_candidate", {}),
            ),
            start=4,
        ):
            blocked = _payload(
                forward_request_from_env(_request(name, arguments, request_id))
            )
            assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched
        assert (package / "router.py").read_text(encoding="utf-8") == old_source

    closure = broker.audit_snapshot()["closure"]
    assert closure["state"] == "terminal_only"
    assert [event["transition"] for event in closure["events"]] == [
        "first_validation_succeeded",
    ]
    assert [event["sequence"] for event in closure["events"]] == [2]
    assert closure["events"][0]["candidate_digest"] == first_validation["digest"]
    rendered = json.dumps(closure, sort_keys=True)
    for forbidden in (
        "router.py",
        "PRIVATE_NONMATCHING_SENTINEL",
        replacement,
        old_source,
        str(package.resolve()),
    ):
        assert forbidden not in rendered


def test_successful_validation_blocks_conflict_and_every_followup_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        router = next(item for item in listed["items"] if item["path"] == "router.py")
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )
        assert validated["status"] == "ok"
        dispatched = list(database_scopes)
        conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": router["sha256"],
                                "replacements": [
                                    {"old": "absent fragment", "new": "unused"}
                                ],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert conflict["stage"] == "terminal_required"
        first_read = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "line": 1}]},
                    4,
                )
            )
        )
        assert first_read["stage"] == "terminal_required"
        blocked = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "symbol": "run"}]},
                    5,
                )
            )
        )
        assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched
        corrected_patch = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 6))
        )
        assert corrected_patch["stage"] == "terminal_required"
        assert database_scopes == dispatched


def test_successful_validation_blocks_schema_retry_before_argument_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        router = next(item for item in listed["items"] if item["path"] == "router.py")
        first = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )
        assert first["status"] == "ok"
        dispatched = list(database_scopes)
        invalid = _payload(
            forward_request_from_env(
                _request("patch_draft_files", {"wrong": "shape"}, 3)
            )
        )
        assert invalid["stage"] == "terminal_required"
        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": router["sha256"],
                                "replacements": [
                                    {
                                        "old": "    return None\n",
                                        "new": "    return {'status': 'ok'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    4,
                )
            )
        )
        assert patched["stage"] == "terminal_required"
        second = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 5))
        )
        assert second["stage"] == "terminal_required"
        assert database_scopes == dispatched

    closure = broker.audit_snapshot()["closure"]
    assert [event["transition"] for event in closure["events"]] == [
        "first_validation_succeeded",
    ]


def test_validation_revision_locks_immediately_after_static_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validated["status"] == "ok"
        dispatched = list(database_scopes)
        for request_id, tool_name in enumerate(
            ("read_draft_files", "patch_draft_files", "validate_candidate"),
            start=2,
        ):
            blocked = _payload(
                forward_request_from_env(_request(tool_name, {}, request_id))
            )
            assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched

    closure = broker.audit_snapshot()["closure"]
    assert closure["state"] == "terminal_only"
    assert closure["events"] == [
        {
            "sequence": 1,
            "transition": "first_validation_succeeded",
            "candidate_digest": validated["digest"],
        }
    ]


def test_validated_digest_is_exposed_only_after_sealed_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert broker.sealed_validated_candidate_digest() is None
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validated["status"] == "ok"
        assert broker.sealed_validated_candidate_digest() is None

    assert broker.sealed_validated_candidate_digest() == validated["digest"]


def test_sealed_lifetime_without_success_has_no_validated_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=False,
    )

    with broker.serve():
        pass

    assert broker.sealed_validated_candidate_digest() is None


def test_post_validation_hidden_capability_call_terminates_closure_before_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validated["status"] == "ok"
        dispatched = list(database_scopes)

        hidden = _payload(forward_request_from_env(_request("not_a_capability", {}, 2)))
        assert hidden["error"] == broker_module._STAGE_BUDGET_ERROR
        assert hidden["stage"] == "terminal_required"
        assert database_scopes == dispatched

        blocked_patch = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 3))
        )
        assert blocked_patch["stage"] == "terminal_required"
        assert database_scopes == dispatched

    audit = broker.audit_snapshot()
    assert audit["events"][1:] == [
        {
            "sequence": 2,
            "tool_name": "unknown",
            "operation": "generic",
            "failed": True,
            "reason_code": "authoring_stage_terminal_required",
        },
        {
            "sequence": 3,
            "tool_name": "patch_draft_files",
            "operation": "generic",
            "failed": True,
            "reason_code": "authoring_stage_terminal_required",
        },
    ]
    assert audit["closure"]["state"] == "terminal_only"
    assert [event["transition"] for event in audit["closure"]["events"]] == [
        "first_validation_succeeded"
    ]


def test_stage_terminal_reservation_aborts_an_allowed_post_validation_patch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert (
            _payload(forward_request_from_env(_request("validate_candidate", {}, 1)))[
                "status"
            ]
            == "ok"
        )
        dispatched = list(database_scopes)
        now[0] = 80.0
        terminal = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 2))
        )
        assert terminal["stage"] == "terminal_required"
        assert database_scopes == dispatched

    audit = broker.audit_snapshot()
    assert audit["events"][1]["reason_code"] == ("authoring_stage_terminal_required")
    assert audit["closure"]["state"] == "terminal_only"


@pytest.mark.parametrize(
    ("stage", "reason_code"),
    [
        ("draft_required", "authoring_stage_draft_required"),
        ("progress_required", "authoring_stage_progress_required"),
        (
            "broad_discovery_closed",
            "authoring_stage_broad_discovery_closed",
        ),
        ("finish_required", "authoring_stage_finish_required"),
        ("validation_required", "authoring_stage_validation_required"),
        ("repair_required", "authoring_stage_repair_required"),
        (
            "revalidation_required",
            "authoring_stage_revalidation_required",
        ),
        ("terminal_required", "authoring_stage_terminal_required"),
    ],
)
def test_stage_responses_have_distinct_value_free_audit_reasons(
    stage: str,
    reason_code: str,
) -> None:
    response = broker_module._tool_stage_budget_response(
        {"id": 1},
        reason=stage,
    )
    assert broker_module._tool_response_audit_reason(response) == reason_code


def test_non_validation_terminal_feedback_does_not_claim_validation() -> None:
    response = broker_module._tool_stage_budget_response(
        {"id": 1},
        reason="terminal_required",
    )
    payload = _payload(response)

    assert "passed static validation" not in payload["message"]
    assert "sealed candidate" not in payload["message"]


@pytest.mark.parametrize(
    ("arguments", "operation"),
    [
        ({"url": "https://example.test"}, "live_url_request"),
        ({"response_handle": "live:opaque"}, "live_response_handle"),
        (
            {"url": "https://example.test", "response_handle": "live:opaque"},
            "live_invalid",
        ),
        ({}, "live_invalid"),
        ({"url": "   "}, "live_invalid"),
    ],
)
def test_live_fetch_audit_operation_retains_only_request_shape(
    arguments: dict[str, object],
    operation: str,
) -> None:
    request = _request("fetch_live_url", arguments, 1)

    assert broker_module._authoring_tool_audit_operation(request) == operation
    assert repr(arguments) not in operation


def test_live_fetch_header_names_enter_sealed_host_audit_without_values() -> None:
    value = "host-audit-private-header-value"
    arguments = {
        "url": "https://example.test/image.jpg",
        "request_headers": {
            "Referer": value,
            "Accept": "image/avif,image/webp",
        },
    }
    request = _request("fetch_live_url", arguments, 1)
    operation = broker_module._authoring_tool_audit_operation(request)
    header_names = broker_module._authoring_tool_audit_request_header_names(request)
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="header-value-free-audit",
    )

    ticket = ledger.admit(
        tool_name="fetch_live_url",
        operation=operation,
        request_header_names=header_names,
    )
    assert ticket == 1
    ledger.complete(ticket, failed=False, reason_code="ok")
    ledger.seal()
    audit = ledger.audit_snapshot()

    rendered = json.dumps(audit, sort_keys=True)
    assert value not in rendered
    assert "image/avif" not in rendered
    assert "Referer" not in rendered
    assert audit["events"] == [
        {
            "sequence": 1,
            "tool_name": "fetch_live_url",
            "operation": "live_url_request",
            "failed": False,
            "reason_code": "ok",
            "request_header_names": ["accept", "referer"],
        }
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        {"url": "https://example.test/image.jpg"},
        {
            "response_handle": "live:opaque",
            "request_headers": {"Referer": "secret"},
        },
        {
            "url": "https://example.test/image.jpg",
            "response_handle": "live:opaque",
            "request_headers": {"Referer": "secret"},
        },
        {
            "url": "https://example.test/image.jpg",
            "request_headers": {"Authorization": "secret"},
        },
        {
            "url": "https://example.test/image.jpg",
            "request_headers": {"Referer": "secret\nsmuggled"},
        },
    ],
)
def test_live_fetch_audit_omits_header_names_for_absent_or_invalid_headers(
    arguments: dict[str, object],
) -> None:
    request = _request("fetch_live_url", arguments, 1)

    assert broker_module._authoring_tool_audit_request_header_names(request) == ()


def test_live_fetch_header_value_canary_is_absent_from_raw_sealed_and_projected_audit() -> None:
    canary = "never-serialize-this-header-value-92fc6e"
    request = _request(
        "fetch_live_url",
        {
            "url": "https://example.test/image.jpg",
            "request_headers": {"Referer": canary},
        },
        1,
    )
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="header-canary-audit",
    )
    ticket = ledger.admit(
        tool_name=broker_module._authoring_tool_audit_name(request),
        operation=broker_module._authoring_tool_audit_operation(request),
        request_header_names=(
            broker_module._authoring_tool_audit_request_header_names(request)
        ),
    )
    assert ticket == 1
    ledger.complete(ticket, failed=False, reason_code="ok")
    raw = ledger.audit_snapshot()
    usage = ledger.seal()
    sealed = ledger.audit_snapshot()
    sealed["closure"] = {
        "profile": "webarchiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }
    projected = project_sealed_authoring_audit(
        sealed,
        sealed_usage=usage,
        expected_binding="header-canary-audit",
        expected_limit=2,
    )

    assert projected is not None
    assert raw["events"][0]["request_header_names"] == ["referer"]
    assert projected["audit"]["events"][0]["request_header_names"] == [
        "referer"
    ]
    assert canary not in json.dumps(raw, sort_keys=True)
    assert canary not in json.dumps(sealed, sort_keys=True)
    assert canary not in json.dumps(projected, sort_keys=True)


def test_invalid_live_fetch_headers_leave_no_name_or_value_in_broker_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sensitive_name = "Authorization"
    sensitive_value = "broker-invalid-header-value-canary"
    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        payload = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {
                        "url": "https://example.test/image.jpg",
                        "request_headers": {sensitive_name: sensitive_value},
                    },
                    1,
                )
            )
        )

    assert payload["error"] == "invalid_request_headers"
    raw = broker.audit_snapshot()
    projected = project_sealed_authoring_audit(
        raw,
        sealed_usage=broker.usage_snapshot(),
        expected_binding="stage-budget-test",
        expected_limit=160,
    )
    assert projected is not None
    assert "request_header_names" not in raw["events"][0]
    for audit in (raw, projected):
        rendered = json.dumps(audit, sort_keys=True)
        assert sensitive_name not in rendered
        assert sensitive_name.casefold() not in rendered
        assert sensitive_value not in rendered


@pytest.mark.parametrize(
    ("payload", "reason_code"),
    [
        (
            {"status": "error", "error": "invalid_body_queries"},
            "live_fetch_body_arguments_invalid",
        ),
        (
            {"status": "error", "error": "ambiguous_live_response"},
            "live_fetch_request_invalid",
        ),
        (
            {"status": "error", "error": "invalid_request_headers"},
            "live_fetch_request_invalid",
        ),
        (
            {"status": "error", "error": "request_headers_url_only"},
            "live_fetch_request_invalid",
        ),
        (
            {"status": "error", "error": "unknown_response_handle"},
            "live_fetch_response_handle_unknown",
        ),
        (
            {"status": "error", "error": "invalid_url"},
            "live_fetch_url_invalid",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": "dns_resolution_failed",
            },
            "live_fetch_dns_failed",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": "non_public_target",
            },
            "live_fetch_target_blocked",
        ),
        (
            {"status": "error", "error": "unknown_fetch_route"},
            "live_fetch_route_invalid",
        ),
        (
            {"status": "error", "error": "fetch_route_unavailable"},
            "live_fetch_route_unavailable",
        ),
        (
            {"status": "error", "error": "rate_limited"},
            "live_fetch_rate_limited",
        ),
        (
            {"status": "error", "error": "global_rate_limit_unavailable"},
            "live_fetch_rate_limit_unavailable",
        ),
        (
            {"status": "error", "error": "live_exploration_disabled"},
            "live_fetch_unavailable",
        ),
        (
            {"status": "error", "error": "model_visible_leakage_blocked"},
            "live_fetch_visibility_blocked",
        ),
        (
            {"status": "error", "error": "model_visibility_scan_unavailable"},
            "live_fetch_visibility_unavailable",
        ),
        (
            {"status": "fetch_failed", "http_status": 403},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 100},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 199},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 300},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 599},
            "live_fetch_http_non2xx",
        ),
        (
            {
                "status": "fetch_failed",
                "http_status": None,
                "error": "PrivateTransportException",
            },
            "live_fetch_transport_failed",
        ),
        (
            {"status": "fetch_failed", "http_status": True},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 99},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 299},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 600},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "error": "transport failed"},
            "live_fetch_other_error",
        ),
        (
            {
                "status": "fetch_failed",
                "http_status": None,
                "error": "",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "fetch_failed",
                "http_status": None,
                "error": ["transport failed"],
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "runtime_error",
                "message": "fixed safe diagnostic",
            },
            "live_fetch_internal_error",
        ),
        (
            {"status": "ok", "error": "rate_limited"},
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": "invented_reason",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": ["dns_resolution_failed"],
            },
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 200},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 700},
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "private_category",
                "message": "fixed safe diagnostic",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": ["runtime_error"],
                "message": "fixed safe diagnostic",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "runtime_error",
                "message": ["fixed safe diagnostic"],
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "runtime_error",
                "message": "fixed safe diagnostic",
                "private": "extra",
            },
            "live_fetch_other_error",
        ),
        (
            {"status": "error", "error": ["untrusted", "shape"]},
            "live_fetch_other_error",
        ),
    ],
)
def test_live_fetch_audit_reason_uses_only_fixed_delivered_payload_classes(
    payload: dict[str, object],
    reason_code: str,
) -> None:
    response = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, separators=(",", ":")),
                }
            ],
            "isError": True,
        },
    }

    assert (
        broker_module._tool_response_audit_reason(
            response,
            tool_name="fetch_live_url",
        )
        == reason_code
    )
    assert broker_module._tool_response_audit_reason(response) == "tool_error"


@pytest.mark.parametrize(
    "reason_code",
    ["digest_mismatch", "replacement_cardinality_mismatch"],
)
def test_patch_conflict_audit_reason_is_bound_to_patch_tool(
    reason_code: str,
) -> None:
    response = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "error",
                            "reason_code": reason_code,
                        },
                        separators=(",", ":"),
                    ),
                }
            ],
            "isError": True,
        },
    }

    assert (
        broker_module._tool_response_audit_reason(
            response,
            tool_name="patch_draft_files",
        )
        == reason_code
    )
    assert (
        broker_module._tool_response_audit_reason(
            response,
            tool_name="read_notes",
        )
        == "tool_error"
    )


@pytest.mark.parametrize(
    ("tool_name", "operation", "reason_code"),
    [
        ("read_notes", "generic", "ok"),
        ("read_notes", "generic", "invalid_tool_arguments"),
        ("patch_draft_files", "generic", "digest_mismatch"),
        (
            "patch_draft_files",
            "generic",
            "replacement_cardinality_mismatch",
        ),
        ("unknown", "generic", "authoring_tool_budget_exhausted"),
        ("read_notes", "generic", "authoring_stage_draft_required"),
        ("read_notes", "generic", "authoring_stage_progress_required"),
        (
            "read_notes",
            "generic",
            "authoring_stage_broad_discovery_closed",
        ),
        ("read_notes", "generic", "authoring_stage_finish_required"),
        ("read_notes", "generic", "authoring_stage_validation_required"),
        ("read_notes", "generic", "authoring_stage_repair_required"),
        (
            "read_notes",
            "generic",
            "authoring_stage_revalidation_required",
        ),
        ("unknown", "generic", "authoring_stage_terminal_required"),
        ("unknown", "generic", "tool_not_allowed"),
        ("unknown", "generic", "jsonrpc_error"),
        ("unknown", "generic", "broker_dispatch_error"),
        ("unknown", "generic", "tool_error"),
        ("fetch_live_url", "live_url_request", "ok"),
        ("fetch_live_url", "live_response_handle", "ok"),
        (
            "fetch_live_url",
            "live_invalid",
            "live_fetch_request_invalid",
        ),
        (
            "fetch_live_url",
            "live_url_request",
            "live_fetch_rate_limited",
        ),
        (
            "fetch_live_url",
            "live_response_handle",
            "live_fetch_response_handle_unknown",
        ),
    ],
)
def test_usage_ledger_accepts_reachable_tool_operation_reason_combinations(
    tool_name: str,
    operation: str,
    reason_code: str,
) -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="reachable-outcome-correlation",
    )
    ticket = ledger.admit(tool_name=tool_name, operation=operation)
    assert ticket == 1

    ledger.complete(
        ticket,
        failed=reason_code != "ok",
        reason_code=reason_code,
    )
    assert ledger.audit_snapshot()["events"][0]["reason_code"] == reason_code
    ledger.seal()


@pytest.mark.parametrize(
    ("tool_name", "operation", "failed", "reason_code"),
    [
        ("read_notes", "generic", True, "live_fetch_rate_limited"),
        (
            "fetch_live_url",
            "live_response_handle",
            True,
            "live_fetch_rate_limited",
        ),
        ("fetch_live_url", "live_invalid", False, "ok"),
        (
            "fetch_live_url",
            "live_url_request",
            True,
            "live_fetch_response_handle_unknown",
        ),
        (
            "fetch_live_url",
            "live_url_request",
            True,
            "digest_mismatch",
        ),
        ("read_notes", "generic", True, "digest_mismatch"),
        (
            "read_notes",
            "generic",
            True,
            "replacement_cardinality_mismatch",
        ),
        ("unknown", "generic", False, "ok"),
        ("unknown", "generic", True, "invalid_tool_arguments"),
        ("fetch_live_url", "live_url_request", True, "tool_not_allowed"),
        (
            "validate_candidate",
            "generic",
            True,
            "authoring_stage_validation_required",
        ),
        (
            "validate_candidate",
            "generic",
            True,
            "authoring_stage_revalidation_required",
        ),
        (
            "patch_draft_files",
            "generic",
            True,
            "authoring_stage_repair_required",
        ),
        (
            "read_draft_files",
            "generic",
            True,
            "authoring_stage_draft_required",
        ),
        (
            "read_draft_files",
            "generic",
            True,
            "authoring_stage_progress_required",
        ),
        (
            "read_generation_guide",
            "generic",
            True,
            "authoring_stage_broad_discovery_closed",
        ),
        (
            "list_draft_files",
            "generic",
            True,
            "authoring_stage_finish_required",
        ),
        ("read_draft_files", "generic", True, "tool_not_allowed"),
    ],
)
def test_usage_ledger_rejects_unreachable_tool_operation_reason_combinations(
    tool_name: str,
    operation: str,
    failed: bool,
    reason_code: str,
) -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="outcome-correlation",
    )
    ticket = ledger.admit(tool_name=tool_name, operation=operation)
    assert ticket == 1

    with pytest.raises(ValueError, match="invalid authoring tool audit outcome"):
        ledger.complete(ticket, failed=failed, reason_code=reason_code)

    snapshot = ledger.snapshot()
    assert snapshot["in_flight_tool_calls"] == 1
    ledger.complete(ticket, failed=True, reason_code="tool_error")
    ledger.seal()


def test_authoring_tool_event_validator_rejects_boolean_sequence() -> None:
    event = broker_module._authoring_tool_audit_event(
        True,
        tool_name="read_notes",
        reason_code="ok",
    )

    assert not broker_module._valid_authoring_tool_audit_event(
        event,
        sequence=1,
    )


def test_closure_gate_self_validation_replays_transition_and_digest_chain(
    tmp_path: Path,
) -> None:
    digest_0 = "a" * 64
    digest_1 = "b" * 64
    malformed_event_lists = [
        [
            {
                "sequence": 1,
                "transition": "repair_mutation_succeeded",
                "before_digest": digest_0,
                "after_digest": digest_1,
                "changed_file_count": 1,
            }
        ],
        [
            {
                "sequence": 1,
                "transition": "repairable_static_validation_failed",
            },
            {
                "sequence": 2,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": digest_1,
            },
        ],
        [
            {
                "sequence": 1,
                "transition": "repairable_static_validation_failed",
            },
            {
                "sequence": 2,
                "transition": "repair_mutation_succeeded",
                "before_digest": digest_0,
                "after_digest": digest_1,
                "changed_file_count": 1,
            },
            {
                "sequence": 3,
                "transition": "repair_mutation_no_delta",
                "before_digest": digest_1,
                "after_digest": digest_1,
                "changed_file_count": 0,
            },
        ],
        [
            {
                "sequence": 1,
                "transition": "repairable_static_validation_failed",
            },
            {
                "sequence": 2,
                "transition": "repair_mutation_succeeded",
                "before_digest": digest_0,
                "after_digest": digest_1,
                "changed_file_count": 1,
            },
            {
                "sequence": 3,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": digest_0,
            },
        ],
        [
            {
                "sequence": 1,
                "transition": "first_validation_succeeded",
                "candidate_digest": digest_0,
            },
            {
                "sequence": 2,
                "transition": "validation_failed_terminal",
            },
        ],
    ]

    for events in malformed_event_lists:
        gate = broker_module._AuthoringClosureGate(
            package_path=tmp_path,
            validation_revision=False,
        )
        gate._events = events
        gate._state = "terminal_only"
        with pytest.raises(AuthoringToolBrokerError, match="audit is invalid"):
            gate.snapshot()


@pytest.mark.parametrize(
    "failure_site",
    ["before_dispatch", "dispatch", "record_result"],
)
def test_repair_host_exception_aborts_closure_and_completes_ticket_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_site: str,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    router = package / "router.py"
    invalid_source = "def run(ctx, request):\n    return (\n"
    router.write_text(invalid_source, encoding="utf-8")
    expected_sha256 = sha256(router.read_bytes()).hexdigest()
    failed_calls: list[str] = []

    if failure_site == "dispatch":
        real_dispatch = broker._dispatch

        def failing_dispatch(
            request: object,
            *,
            live_response_cache: dict[str, object],
        ) -> dict[str, object] | None:
            if broker_module._direct_tool_call_name(request) == "patch_draft_files":
                failed_calls.append(failure_site)
                raise RuntimeError("synthetic host dispatch failure")
            return real_dispatch(
                request,
                live_response_cache=live_response_cache,
            )

        monkeypatch.setattr(broker, "_dispatch", failing_dispatch)
    elif failure_site == "before_dispatch":
        real_before_dispatch = broker_module._AuthoringClosureGate.before_dispatch

        def failing_before_dispatch(
            gate: object,
            request: object,
        ) -> None:
            if broker_module._direct_tool_call_name(request) == "patch_draft_files":
                failed_calls.append(failure_site)
                raise RuntimeError("synthetic closure baseline failure")
            real_before_dispatch(gate, request)  # type: ignore[arg-type]

        monkeypatch.setattr(
            broker_module._AuthoringClosureGate,
            "before_dispatch",
            failing_before_dispatch,
        )
    else:
        real_record_result = broker_module._AuthoringClosureGate.record_result

        def failing_record_result(
            gate: object,
            sequence: int,
            request: object,
            response: object,
        ) -> object:
            if broker_module._direct_tool_call_name(request) == "patch_draft_files":
                failed_calls.append(failure_site)
                raise RuntimeError("synthetic closure result failure")
            return real_record_result(  # type: ignore[arg-type]
                gate,
                sequence,
                request,
                response,
            )

        monkeypatch.setattr(
            broker_module._AuthoringClosureGate,
            "record_result",
            failing_record_result,
        )

    patch_request = _request(
        "patch_draft_files",
        {
            "files": [
                {
                    "path": "router.py",
                    "expected_sha256": expected_sha256,
                    "replacements": [
                        {
                            "old": "    return (\n",
                            "new": "    return None\n",
                        }
                    ],
                }
            ]
        },
        2,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert first_validation["error"] == "validation_failed"
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(patch_request)

        dispatched_after_failure = list(database_scopes)
        blocked = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 3))
        )
        assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_failure
        live_usage = broker.usage_snapshot()
        assert live_usage["completed_tool_calls"] == 3
        assert live_usage["in_flight_tool_calls"] == 0

    assert failed_calls == [failure_site]
    audit = broker.audit_snapshot()
    assert audit["state"] == "sealed"
    assert audit["events"][1]["reason_code"] == "broker_dispatch_error"
    assert audit["events"][2]["reason_code"] == "authoring_stage_terminal_required"
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"] == [
        {
            "sequence": 1,
            "transition": "repairable_static_validation_failed",
        }
    ]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )
    assert broker.usage_snapshot()["completed_tool_calls"] == 3

    with broker.serve():
        pass


def test_post_reservation_stage_exception_aborts_and_does_not_poison_repeat_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock_calls = 0

    def flaky_clock() -> float:
        nonlocal clock_calls
        clock_calls += 1
        if clock_calls == 2:
            raise RuntimeError("synthetic stage clock failure")
        return 0.0

    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=flaky_clock,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(_request("read_notes", {}, 1))
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 1
        assert usage["completed_tool_calls"] == 1
        assert usage["failed_tool_calls"] == 1
        assert usage["in_flight_tool_calls"] == 0
        assert broker.audit_snapshot()["closure"]["state"] == "terminal_only"

    assert broker.usage_snapshot()["state"] == "sealed"
    with broker.serve():
        pass


def test_closure_gate_initialization_failure_does_not_publish_or_poison_lifetime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    real_gate = broker_module._AuthoringClosureGate
    gate_calls = 0

    def flaky_gate(**kwargs: object) -> object:
        nonlocal gate_calls
        gate_calls += 1
        if gate_calls == 1:
            raise RuntimeError("synthetic closure initialization failure")
        return real_gate(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(broker_module, "_AuthoringClosureGate", flaky_gate)

    with pytest.raises(RuntimeError, match="closure initialization"):
        with broker.serve():
            pass
    with pytest.raises(AuthoringToolBrokerError, match="usage is unavailable"):
        broker.usage_snapshot()

    with broker.serve():
        pass
    assert broker.usage_snapshot()["state"] == "sealed"


def test_live_audit_snapshot_waits_for_atomic_closure_and_ledger_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    completion_started = Event()
    release_completion = Event()
    snapshot_finished = Event()
    real_complete = broker_module._AuthoringToolUsageLedger.complete

    def pausing_complete(
        ledger: object,
        ticket: int,
        *,
        failed: bool,
        reason_code: str | None = None,
    ) -> None:
        if ticket == 1 and not completion_started.is_set():
            completion_started.set()
            assert release_completion.wait(2.0)
        real_complete(  # type: ignore[arg-type]
            ledger,
            ticket,
            failed=failed,
            reason_code=reason_code,
        )

    monkeypatch.setattr(
        broker_module._AuthoringToolUsageLedger,
        "complete",
        pausing_complete,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)

        def snapshot() -> dict[str, object]:
            try:
                return broker.audit_snapshot()
            finally:
                snapshot_finished.set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            request_future = executor.submit(
                forward_request_from_env,
                _request("validate_candidate", {}, 1),
            )
            assert completion_started.wait(2.0)
            snapshot_future = executor.submit(snapshot)
            snapshot_was_atomic = not snapshot_finished.wait(0.05)
            release_completion.set()
            assert _payload(request_future.result(timeout=2.0))["status"] == "ok"
            audit = snapshot_future.result(timeout=2.0)

        assert snapshot_was_atomic
        assert [event["sequence"] for event in audit["events"]] == [1]
        assert [event["sequence"] for event in audit["closure"]["events"]] == [1]


def test_repeat_serve_never_pairs_new_ledger_with_previous_closure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    with broker.serve():
        pass

    initialization_started = Event()
    release_initialization = Event()
    real_init = broker_module._AuthoringClosureGate.__init__

    def pausing_init(
        gate: object,
        *,
        package_path: Path,
        validation_revision: bool,
    ) -> None:
        initialization_started.set()
        assert release_initialization.wait(2.0)
        real_init(  # type: ignore[arg-type]
            gate,
            package_path=package_path,
            validation_revision=validation_revision,
        )

    monkeypatch.setattr(
        broker_module._AuthoringClosureGate,
        "__init__",
        pausing_init,
    )

    def repeat_serve() -> None:
        with broker.serve():
            pass

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(repeat_serve)
        assert initialization_started.wait(2.0)
        audit = broker.audit_snapshot()
        release_initialization.set()
        future.result(timeout=2.0)

    assert audit["state"] == "sealed"
    assert audit["closure"]["lifetime_state"] == "sealed"


def test_socket_allocation_failure_removes_private_directory_and_allows_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    real_socket = broker_module.socket.socket
    real_mkdtemp = broker_module.tempfile.mkdtemp
    created_directories: list[Path] = []

    def tracked_mkdtemp(*args: object, **kwargs: object) -> str:
        created = real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]
        created_directories.append(Path(created))
        return created

    def fail_socket(*_args: object, **_kwargs: object) -> object:
        raise OSError("synthetic socket allocation failure")

    monkeypatch.setattr(broker_module.tempfile, "mkdtemp", tracked_mkdtemp)
    monkeypatch.setattr(broker_module.socket, "socket", fail_socket)
    with pytest.raises(AuthoringToolBrokerError, match="listener"):
        with broker.serve():
            pass
    assert len(created_directories) == 1
    assert not created_directories[0].exists()

    monkeypatch.setattr(broker_module.socket, "socket", real_socket)
    with broker.serve():
        pass


def test_shutdown_timeout_is_bounded_aborts_and_reaps_lifetime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        broker_module,
        "_BROKER_SHUTDOWN_TIMEOUT_SECONDS",
        0.05,
    )
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    dispatch_started = Event()
    release_dispatch = Event()
    lifetime_reaped = Event()
    real_dispatch = broker._dispatch
    real_seal_lifetime = broker._seal_lifetime

    def blocking_dispatch(
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, object] | None:
        if broker_module._direct_tool_call_name(request) == "read_notes":
            dispatch_started.set()
            assert release_dispatch.wait(2.0)
        return real_dispatch(
            request,
            live_response_cache=live_response_cache,
        )

    def tracked_seal_lifetime(lifetime: object) -> None:
        try:
            real_seal_lifetime(lifetime)  # type: ignore[arg-type]
        finally:
            lifetime_reaped.set()

    monkeypatch.setattr(broker, "_dispatch", blocking_dispatch)
    monkeypatch.setattr(broker, "_seal_lifetime", tracked_seal_lifetime)
    executor = ThreadPoolExecutor(max_workers=1)
    request_future = None
    try:
        with pytest.raises(AuthoringToolBrokerError, match="did not stop"):
            with broker.serve() as capability:
                for name, value in capability.environment().items():
                    monkeypatch.setenv(name, value)
                request_future = executor.submit(
                    forward_request_from_env,
                    _request("read_notes", {}, 1),
                )
                assert dispatch_started.wait(2.0)
        assert not lifetime_reaped.is_set()
    finally:
        release_dispatch.set()
        if request_future is not None:
            request_future.result(timeout=2.0)
        executor.shutdown(wait=True)

    assert lifetime_reaped.wait(2.0)
    assert broker.usage_snapshot()["state"] == "sealed"
    assert broker.audit_snapshot()["closure"]["state"] == "open"
    with broker.serve():
        pass


@pytest.mark.parametrize(
    ("field_name", "limit"),
    [
        ("max_files", 1),
        ("max_file_bytes", 8),
        ("max_total_bytes", 8),
    ],
)
def test_closure_capture_limits_abort_without_path_or_in_flight_ticket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
    limit: int,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    private_path = "PRIVATE_CLOSURE_LIMIT_SENTINEL.py"
    (package / private_path).write_text("x = 'bounded'\n", encoding="utf-8")
    monkeypatch.setattr(
        broker_module,
        "_AUTHORING_CLOSURE_CAPTURE_LIMITS",
        replace(
            broker_module._AUTHORING_CLOSURE_CAPTURE_LIMITS,
            **{field_name: limit},
        ),
    )
    with pytest.raises(AuthoringToolBrokerError) as captured:
        broker_module._capture_closure_tree(package)
    assert str(captured.value) == broker_module._AUTHORING_CLOSURE_LIMIT_ERROR
    assert private_path not in str(captured.value)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(_request("validate_candidate", {}, 1))
        usage = broker.usage_snapshot()
        assert usage["completed_tool_calls"] == 1
        assert usage["failed_tool_calls"] == 1
        assert usage["in_flight_tool_calls"] == 0
        audit = broker.audit_snapshot()
        assert audit["events"][0]["reason_code"] == "broker_dispatch_error"
        assert audit["closure"]["state"] == "terminal_only"
        assert private_path not in json.dumps(audit, sort_keys=True)


def test_charged_stage_guard_requires_a_successful_fresh_mutation_after_20_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(tmp_path, monkeypatch)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 21):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 21)))
        assert blocked["error"] == broker_module._STAGE_BUDGET_ERROR
        assert blocked["stage"] == "draft_required"
        assert database_scopes.count("open") == 20
        blocked_contract_read = _payload(
            forward_request_from_env(
                _request(
                    "read_generation_guide",
                    {"topic": "package"},
                    22,
                )
            )
        )
        assert blocked_contract_read["stage"] == "draft_required"
        assert database_scopes.count("open") == 20

        invalid_mutation = _payload(
            forward_request_from_env(_request("write_draft_files", {"files": []}, 23))
        )
        assert invalid_mutation["error"] == "invalid_tool_arguments"
        assert database_scopes.count("open") == 21
        still_blocked = _payload(
            forward_request_from_env(_request("read_notes", {}, 24))
        )
        assert still_blocked["stage"] == "draft_required"
        assert database_scopes.count("open") == 21

        written = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def run(ctx, request):\n    return None\n",
                            }
                        ]
                    },
                    25,
                )
            )
        )
        assert written["status"] == "ok"
        assert (package / "router.py").is_file()
        missing_lifecycle = _payload(
            forward_request_from_env(_request("read_notes", {}, 26))
        )
        assert missing_lifecycle["stage"] == "draft_required"
        lifecycle = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "lifecycle.py",
                                "content": (
                                    "LIMITS = {'validation': {}, 'runtime': {}}\n"
                                    "def prepare(ctx):\n    return None\n"
                                    "def trial(ctx):\n    return None\n"
                                ),
                            }
                        ]
                    },
                    27,
                )
            )
        )
        assert lifecycle["status"] == "ok"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 28)))["status"]
            == "ok"
        )
        assert database_scopes.count("open") == 24
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 28
        assert usage["failed_tool_calls"] == 5
        assert usage["rejected_tool_calls"] == 0

    assert broker.usage_snapshot()["state"] == "sealed"


def test_existing_draft_reaches_40_discovery_50_finish_and_70_validation_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 36):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        for request_id in range(36, 41):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        closure_due = _payload(forward_request_from_env(_request("read_notes", {}, 41)))
        assert closure_due["stage"] == "broad_discovery_closed"
        assert database_scopes.count("open") == 40

        guide = _payload(
            forward_request_from_env(
                _request(
                    "read_generation_guide",
                    {"topic": "package"},
                    42,
                )
            )
        )
        assert guide["status"] == "ok"
        for request_id in range(43, 51):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        finish_due = _payload(
            forward_request_from_env(
                _request(
                    "read_generation_guide",
                    {"topic": "package"},
                    51,
                )
            )
        )
        assert finish_due["stage"] == "finish_required"
        for request_id in range(52, 71):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        validation_due = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 71))
        )
        assert validation_due["stage"] == "validation_required"
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 72))
        )
        assert validated["status"] == "ok"
        assert database_scopes.count("open") == 69
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 72
        assert usage["failed_tool_calls"] == 3
        assert usage["rejected_tool_calls"] == 0


def test_count_terminal_boundary_blocks_whitespace_validate_and_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 71):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        for request_id in range(71, 81):
            validation_due = _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )
            assert validation_due["stage"] == "validation_required"
        terminal = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 81))
        )
        too_late = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 82))
        )

    assert terminal["stage"] == "terminal_required"
    assert too_late["stage"] == "terminal_required"
    assert database_scopes.count("open") == 70
    assert broker.audit_snapshot()["closure"]["state"] == "terminal_only"
    assert [
        event["reason_code"] for event in broker.audit_snapshot()["events"][-2:]
    ] == [
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]
    assert broker.audit_snapshot()["closure"]["events"] == []
    assert (
        project_sealed_authoring_audit(
            broker.audit_snapshot(),
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_call_tool_stage_classification_tracks_invocation_not_description() -> None:
    invoked = broker_module._authoring_stage_tool(
        _request(
            "call_tool",
            {"name": "merge_page_codecs", "arguments": {}},
            1,
        )
    )
    described = broker_module._authoring_stage_tool(
        _request("describe_tool", {"name": "merge_page_codecs"}, 2)
    )
    direct_bypass = broker_module._authoring_stage_tool(
        _request(
            "call_tool",
            {"name": "write_draft_files", "arguments": {}},
            3,
        )
    )
    whitespace_merge = broker_module._authoring_stage_tool(
        _request(
            "call_tool",
            {"name": "merge_page_codecs ", "arguments": {}},
            4,
        )
    )

    assert (
        invoked.effective_name,
        invoked.draft,
        invoked.post_discovery,
        invoked.finish,
        invoked.mutation,
    ) == (
        "merge_page_codecs",
        True,
        True,
        False,
        True,
    )
    assert (
        described.draft,
        described.post_discovery,
        described.finish,
        described.mutation,
    ) == (
        True,
        True,
        False,
        False,
    )
    assert (
        direct_bypass.draft,
        direct_bypass.post_discovery,
        direct_bypass.finish,
        direct_bypass.mutation,
    ) == (False, False, False, False)
    assert (
        whitespace_merge.effective_name,
        whitespace_merge.draft,
        whitespace_merge.post_discovery,
        whitespace_merge.finish,
        whitespace_merge.mutation,
    ) == ("call_tool", False, False, False, False)

    finish_direct = broker_module._authoring_stage_tool(
        _request("validate_candidate", {}, 5)
    )
    codec_direct = broker_module._authoring_stage_tool(
        _request("induce_page_codec", {}, 6)
    )
    assert (
        finish_direct.draft,
        finish_direct.post_discovery,
        finish_direct.finish,
        finish_direct.mutation,
    ) == (True, True, True, False)
    assert (
        codec_direct.draft,
        codec_direct.post_discovery,
        codec_direct.finish,
        codec_direct.mutation,
    ) == (True, True, False, True)


def test_parallel_mixed_stage_batch_cannot_block_a_fresh_draft_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(tmp_path, monkeypatch)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 21):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )
        requests = [
            *(_request("read_notes", {}, request_id) for request_id in range(21, 25)),
            _request(
                "write_draft_files",
                {
                    "files": [
                        {
                            "path": "router.py",
                            "content": "def run(ctx, request):\n    return None\n",
                        },
                        {
                            "path": "lifecycle.py",
                            "content": (
                                "LIMITS = {'validation': {}, 'runtime': {}}\n"
                                "def prepare(ctx):\n    return None\n"
                                "def trial(ctx):\n    return None\n"
                            ),
                        },
                    ]
                },
                25,
            ),
            *(_request("read_notes", {}, request_id) for request_id in range(26, 29)),
        ]

        def invoke(request: dict[str, object]) -> dict[str, object]:
            return _payload(forward_request_from_env(request))

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(invoke, requests))

        assert results[4]["status"] == "ok"
        assert (package / "router.py").is_file()
        assert (package / "lifecycle.py").is_file()
        blocked_count = sum(
            result.get("error") == broker_module._STAGE_BUDGET_ERROR
            for result in results
        )
        assert all(
            result.get("status") == "ok"
            or result.get("error") == broker_module._STAGE_BUDGET_ERROR
            for result in results
        )
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 29)))["status"]
            == "ok"
        )
        assert database_scopes.count("open") == 29 - blocked_count
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 29
        assert usage["failed_tool_calls"] == blocked_count
        assert usage["in_flight_tool_calls"] == 0

    sealed = broker.usage_snapshot()
    assert sealed["state"] == "sealed"
    assert sealed["accepted_tool_calls"] == sealed["completed_tool_calls"]


def test_broker_charges_a_call_when_response_delivery_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    real_send = broker_module._send_json_line

    def fail_result_delivery(connection: object, value: object) -> None:
        if (
            current_thread().name == "site-ai-authoring-tool-broker"
            and isinstance(value, dict)
            and set(value) == {"response"}
        ):
            raise BrokenPipeError("synthetic disconnected client")
        real_send(connection, value)  # type: ignore[arg-type]

    monkeypatch.setattr(broker_module, "_send_json_line", fail_result_delivery)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {"files": [{"path": "value.txt", "content": "written"}]},
                    1,
                )
            )
        live = broker.usage_snapshot()
        assert live["accepted_tool_calls"] == 1
        assert live["completed_tool_calls"] == 1
        assert live["failed_tool_calls"] == 0
        assert live["response_delivery_failures"] == 1

    assert (package / "value.txt").read_text(encoding="utf-8") == "written"
    assert broker.usage_snapshot()["state"] == "sealed"


def test_authoring_tool_usage_reservation_is_atomic_and_seals_strictly() -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=11,
        usage_binding="parallel-ledger",
    )

    def reserve_and_complete(_index: int) -> bool:
        ticket = ledger.admit()
        if ticket is None:
            return False
        ledger.complete(ticket, failed=True)
        return True

    with ThreadPoolExecutor(max_workers=32) as executor:
        admitted = list(executor.map(reserve_and_complete, range(64)))

    active = ledger.snapshot()
    assert sum(admitted) == 11
    assert active["state"] == "active"
    assert active["attempted_tool_calls"] == 64
    assert active["accepted_tool_calls"] == 11
    assert active["completed_tool_calls"] == 11
    assert active["failed_tool_calls"] == 11
    assert active["in_flight_tool_calls"] == 0
    assert active["rejected_tool_calls"] == 53
    sealed = ledger.seal()
    assert sealed["state"] == "sealed"
    assert sealed["accepted_tool_calls"] == sealed["completed_tool_calls"]
    with pytest.raises(AuthoringToolBrokerError, match="already sealed"):
        ledger.admit()


def test_atomic_admission_cannot_seal_nonterminal_budget_suffix_at_projector() -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=160,
        usage_binding="bounded-parallel-ledger",
    )

    def admit_and_complete(_index: int) -> str:
        try:
            ticket = ledger.admit()
        except broker_module._AuthoringToolAuditEventLimitExceeded:
            return "transport_closed"
        if ticket is None:
            return "budget_rejected"
        ledger.complete(
            ticket,
            failed=True,
            reason_code="authoring_stage_draft_required",
        )
        return "accepted"

    with ThreadPoolExecutor(max_workers=64) as executor:
        outcomes = list(executor.map(admit_and_complete, range(320)))

    assert outcomes.count("accepted") == 160
    assert outcomes.count("budget_rejected") == 96
    assert outcomes.count("transport_closed") == 64
    usage = ledger.seal()
    audit = ledger.audit_snapshot()
    audit["closure"] = {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }
    assert usage["attempted_tool_calls"] == 256
    assert usage["accepted_tool_calls"] == 160
    assert usage["rejected_tool_calls"] == 96
    assert len(audit["events"]) == 256
    assert [event["sequence"] for event in audit["events"]] == list(range(1, 257))
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding="bounded-parallel-ledger",
            expected_limit=160,
        )
        is None
    )


def test_authoring_tool_limit_256_completes_then_request_257_closes_gate() -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=256,
        usage_binding="exact-projector-boundary",
    )
    for _index in range(256):
        ticket = ledger.admit()
        assert ticket is not None
        ledger.complete(
            ticket,
            failed=True,
            reason_code="authoring_stage_draft_required",
        )

    with pytest.raises(
        broker_module._AuthoringToolAuditEventLimitExceeded,
        match="audit event budget is exhausted",
    ):
        ledger.admit()

    sealed = ledger.seal()
    assert sealed["attempted_tool_calls"] == 256
    assert sealed["accepted_tool_calls"] == 256
    assert sealed["completed_tool_calls"] == 256
    assert sealed["rejected_tool_calls"] == 0
    assert sealed["in_flight_tool_calls"] == 0


def test_broker_closes_transport_before_request_257_reservation_or_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        tool_call_limit=256,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 257):
            response = forward_request_from_env(
                _request("removed_hidden_tool", {}, request_id)
            )
            assert response is not None
        closed = forward_request_from_env(_request("removed_hidden_tool", {}, 257))
        assert closed == {
            "jsonrpc": "2.0",
            "id": 257,
            "error": {
                "code": -32000,
                "message": "authoring_tool_audit_transport_closed",
            },
        }
        with pytest.raises(AuthoringToolBrokerError, match="request failed"):
            forward_request_from_env(_request("removed_hidden_tool", {}, 258))
        live_usage = broker.usage_snapshot()
        assert live_usage["attempted_tool_calls"] == 256
        assert live_usage["completed_tool_calls"] == 256
        assert live_usage["in_flight_tool_calls"] == 0
        socket_path = capability.socket_path

    sealed_usage = broker.usage_snapshot()
    sealed_audit = broker.audit_snapshot()
    assert sealed_usage["state"] == "sealed"
    assert sealed_usage["attempted_tool_calls"] == 256
    assert len(sealed_audit["events"]) == 256
    assert database_scopes == []
    assert not socket_path.exists()


def test_authoring_tool_usage_live_snapshot_reports_in_flight_call() -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding=None,
    )
    ticket = ledger.admit(tool_name="read_notes")
    assert ticket is not None
    assert ledger.snapshot()["in_flight_tool_calls"] == 1
    with pytest.raises(AuthoringToolBrokerError, match="calls in flight"):
        ledger.seal()
    ledger.complete(ticket, failed=False)
    assert ledger.seal()["state"] == "sealed"


def test_authoring_tool_usage_rejects_impossible_early_budget_rejection() -> None:
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="impossible-rejection",
    )
    ledger._rejected = 1
    ledger._next_ticket = 2
    ledger._events[1] = broker_module._authoring_tool_audit_event(
        1,
        tool_name="unknown",
        reason_code="authoring_tool_budget_exhausted",
    )

    with pytest.raises(AuthoringToolBrokerError, match="ledger is invalid"):
        ledger.snapshot()


@pytest.mark.parametrize(
    "invalid_limit",
    [True, 0, -1, 1.0, "160", 257, 10**1000],
)
def test_broker_rejects_a_malformed_tool_call_limit(
    tmp_path: Path,
    invalid_limit: object,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="tool_call_limit"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            tool_call_limit=invalid_limit,  # type: ignore[arg-type]
        )


def test_broker_accepts_exact_projector_tool_event_limit(tmp_path: Path) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    broker = AuthoringToolBroker(
        session_scope=lambda: None,  # type: ignore[arg-type]
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=256,
    )

    assert broker._tool_call_limit == 256
    assert broker._stage_limit == broker_module._AUTHORING_STAGE_MAX_CALLS == 100


@pytest.mark.parametrize("apex_domain_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_broker_accepts_any_apex_database_integer(
    tmp_path: Path,
    apex_domain_id: int,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    broker = AuthoringToolBroker(
        session_scope=lambda: None,  # type: ignore[arg-type]
        apex_domain_id=apex_domain_id,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )

    assert broker._apex_domain_id == apex_domain_id


@pytest.mark.parametrize(
    "apex_domain_id",
    (True, "1", 1.0, -(1 << 31) - 1, 1 << 31),
)
def test_broker_rejects_non_database_apex_ids(
    tmp_path: Path,
    apex_domain_id: object,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="apex_domain_id"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=apex_domain_id,  # type: ignore[arg-type]
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
        )


def test_fresh_stage_envelope_keeps_a_lower_round_limit(tmp_path: Path) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    broker = AuthoringToolBroker(
        session_scope=lambda: None,  # type: ignore[arg-type]
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=80,
    )

    assert broker._tool_call_limit == broker._stage_limit == 80


@pytest.mark.parametrize(
    "invalid_binding",
    ["", "../generation", "generation/one", "x" * 257, 7],
)
def test_broker_rejects_a_malformed_usage_binding(
    tmp_path: Path,
    invalid_binding: object,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="usage_binding"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            usage_binding=invalid_binding,  # type: ignore[arg-type]
        )


def test_broker_rejects_a_malformed_reference_digest(tmp_path: Path) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    with pytest.raises(ValueError, match="reference SHA-256"):
        AuthoringToolBroker(
            session_scope=lambda: None,  # type: ignore[arg-type]
            apex_domain_id=7,
            apex_hostname="example.test",
            candidate_knowledge_scope_id="job-test",
            package_path=package,
            reference_root=reference,
            reference_sha256="A" * 64,
        )


def test_broker_binds_reference_tool_reads_to_the_configured_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    expected = "b" * 64
    observed: list[tuple[object, object]] = []
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)

    @contextmanager
    def sessions():
        with bind_execution_scope(scope):
            yield SimpleNamespace()

    def list_reference(root: object, **kwargs: object) -> dict[str, object]:
        observed.append((root, kwargs.get("expected_sha256")))
        return {"status": "ok", "items": []}

    monkeypatch.setattr(agent_reference, "list_reference_files", list_reference)
    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        reference_sha256=expected,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listing = _payload(
            forward_request_from_env(_request("list_tools", {}, 30))
        )
        description = _payload(
            forward_request_from_env(
                _request(
                    "describe_tool",
                    {"name": "list_reference_files"},
                    31,
                )
            )
        )
        payload = _payload(
            forward_request_from_env(
                _request(
                    "call_tool",
                    {"name": "list_reference_files", "arguments": {}},
                    32,
                )
            )
        )

    assert "list_reference_files" in {
        item["name"] for item in listing["tools"]
    }
    assert description["name"] == "list_reference_files"
    assert payload == {"status": "ok", "items": []}
    assert observed == [(str(reference), expected)]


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
        candidate_knowledge_scope_id="job-test",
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
            forward_request_from_env(_request("read_draft_files", {}, 1))

    usage = broker.usage_snapshot()
    assert usage["state"] == "sealed"
    assert usage["attempted_tool_calls"] == 0
    assert usage["accepted_tool_calls"] == 0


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
        candidate_knowledge_scope_id="job-test",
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
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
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

    restarted = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
    )
    with restarted.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        read_after_restart = _payload(
            forward_request_from_env(
                _request("read_knowledge", {"path": candidate_path}, 8)
            )
        )

    assert written["status"] == "ok"
    assert [item["path"] for item in listed["items"]] == [candidate_path]
    assert read["content"].startswith("Checkpoint expensive nested work")
    assert read_after_restart["content"].startswith("Checkpoint expensive nested work")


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


def test_time_only_ledger_samples_without_closing_tool_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    ledger = broker_module._AuthoringToolUsageLedger(
        limit=1,
        usage_binding="time-only-ledger",
        time_only=True,
    )
    for _index in range(300):
        ticket = ledger.admit(tool_name="list_tools")
        assert ticket is not None
        ledger.complete(ticket, failed=False, reason_code="ok")
    usage = ledger.seal()
    audit = ledger.audit_snapshot()
    audit["closure"] = {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }

    assert usage["attempted_tool_calls"] == 300
    assert usage["accepted_tool_calls"] == 300
    assert usage["limit"] is None
    assert usage["rejected_tool_calls"] == 0
    assert usage["exhausted"] is False
    assert len(audit["events"]) == 256
    assert [event["sequence"] for event in audit["events"][:2]] == [1, 2]
    assert [event["sequence"] for event in audit["events"][-2:]] == [299, 300]
    projection = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding="time-only-ledger",
        expected_limit=1,
    )
    assert projection is not None
    assert projection["usage"]["accepted_tool_calls"] == 300
    assert projection["usage"]["limit"] is None


def test_time_only_stage_and_validation_live_fetch_have_no_count_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
        tool_call_limit=12,
        wall_time_limit_seconds=1.0,
    )
    assert broker._time_only is True
    assert broker._restricted_tool_call_gate("fetch_live_url") is None
    assert broker._restricted_tool_call_gate("fetch_live_url") is None

    stage = broker_module._AuthoringStageBudget(
        limit=12,
        draft_established=False,
        time_only=True,
        wall_time_limit_seconds=1.0,
        clock=lambda: 10_000.0,
    )
    tool = broker_module._AuthoringStageTool(
        effective_name="fetch_live_url",
        draft=False,
        post_discovery=False,
        finish=False,
        mutation=False,
    )
    for ticket in range(1, 301):
        assert stage.block_reason(ticket, tool) is None
        response, close_closure, transition = stage.record_result(
            ticket,
            tool,
            _successful_stage_response(),
            required_skeleton_present=False,
            mutation_changed=None,
        )
        assert _payload(response)["status"] == "ok"
        assert close_closure is False
        assert transition is None


def test_time_only_wall_advisories_are_monotonic_once_and_never_gate() -> None:
    now = [0.0]
    stage = broker_module._AuthoringStageBudget(
        limit=12,
        draft_established=False,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    tools = (
        broker_module._AuthoringStageTool(
            effective_name="fetch_live_url",
            draft=False,
            post_discovery=False,
            finish=False,
            mutation=False,
        ),
        broker_module._AuthoringStageTool(
            effective_name="write_draft_files",
            draft=True,
            post_discovery=True,
            finish=True,
            mutation=True,
        ),
        broker_module._AuthoringStageTool(
            effective_name="read_generation_guide",
            draft=False,
            post_discovery=True,
            finish=False,
            mutation=False,
        ),
    )

    notices: list[str] = []
    request_id = 0
    for now_value, tool in (
        (29.999, tools[0]),
        (30.0, tools[0]),
        (49.999, tools[1]),
        (50.0, tools[2]),
        (69.999, tools[1]),
        (70.0, tools[0]),
        (99.999, tools[0]),
    ):
        request_id += 1
        now[0] = now_value
        assert stage.block_reason(request_id, tool) is None
        response, close_closure, transition = stage.record_result(
            request_id,
            tool,
            _successful_stage_response(),
            required_skeleton_present=(tool.mutation),
            mutation_changed=(True if tool.mutation else None),
        )
        payload = _payload(response)
        if "authoring_stage_notice" in payload:
            notices.append(payload["authoring_stage_notice"])
        assert close_closure is False
        assert transition is None

    assert notices == [
        broker_module._TIME_ONLY_SKELETON_NOTICE,
        broker_module._TIME_ONLY_CONVERGE_NOTICE,
        broker_module._TIME_ONLY_URGENT_NOTICE,
    ]
    for notice in notices:
        assert "All authoring tools remain available until the sole deadline" in notice
        assert "adds no gate" in notice
        assert "example.test" not in notice
        assert "validate early" not in notice
        assert "validate now" not in notice
        assert "semantic" in notice


def test_time_only_first_late_success_emits_only_urgent_advisory() -> None:
    now = [0.0]
    stage = broker_module._AuthoringStageBudget(
        limit=12,
        draft_established=True,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    now[0] = 70.0
    tool = broker_module._AuthoringStageTool(
        effective_name="list_draft_files",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )

    notices: list[str] = []
    for ticket in range(1, 4):
        assert stage.block_reason(ticket, tool) is None
        response, close_closure, transition = stage.record_result(
            ticket,
            tool,
            _successful_stage_response(),
            required_skeleton_present=False,
            mutation_changed=None,
        )
        payload = _payload(response)
        if "authoring_stage_notice" in payload:
            notices.append(payload["authoring_stage_notice"])
        assert close_closure is False
        assert transition is None

    assert notices == [broker_module._TIME_ONLY_URGENT_NOTICE]


def test_time_only_skeleton_advisory_tracks_current_tree_without_gating() -> None:
    now = [0.0]
    stage = broker_module._AuthoringStageBudget(
        limit=12,
        draft_established=True,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    tool = broker_module._AuthoringStageTool(
        effective_name="list_draft_files",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )

    now[0] = 30.0
    assert stage.block_reason(1, tool) is None
    response, close_closure, transition = stage.record_result(
        1,
        tool,
        _successful_stage_response(),
        required_skeleton_present=True,
        mutation_changed=None,
    )
    assert "authoring_stage_notice" not in _payload(response)
    assert close_closure is False
    assert transition is None

    now[0] = 40.0
    assert stage.block_reason(2, tool) is None
    response, close_closure, transition = stage.record_result(
        2,
        tool,
        _successful_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert _payload(response)["authoring_stage_notice"] == (
        broker_module._TIME_ONLY_SKELETON_NOTICE
    )
    assert close_closure is False
    assert transition is None


def test_time_only_advisory_waits_for_success_and_skips_validation() -> None:
    now = [0.0]
    stage = broker_module._AuthoringStageBudget(
        limit=12,
        draft_established=True,
        time_only=True,
        wall_time_limit_seconds=100.0,
        clock=lambda: now[0],
    )
    now[0] = 50.0
    ordinary = broker_module._AuthoringStageTool(
        effective_name="list_draft_files",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )
    validation = broker_module._AuthoringStageTool(
        effective_name="validate_candidate",
        draft=True,
        post_discovery=True,
        finish=True,
        mutation=False,
    )

    assert stage.block_reason(1, ordinary) is None
    failed, close_closure, transition = stage.record_result(
        1,
        ordinary,
        _failed_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert "authoring_stage_notice" not in _payload(failed)
    assert close_closure is False
    assert transition is None

    assert stage.block_reason(2, validation) is None
    validated, close_closure, transition = stage.record_result(
        2,
        validation,
        _successful_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert "authoring_stage_notice" not in _payload(validated)
    assert close_closure is False
    assert transition is None

    assert stage.block_reason(3, ordinary) is None
    noticed, close_closure, transition = stage.record_result(
        3,
        ordinary,
        _successful_stage_response(),
        required_skeleton_present=False,
        mutation_changed=None,
    )
    assert _payload(noticed)["authoring_stage_notice"] == (
        broker_module._TIME_ONLY_CONVERGE_NOTICE
    )
    assert close_closure is False
    assert transition is None


def test_time_only_broker_passes_wall_limit_to_advisory_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    now = [0.0]
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 50.0
        noticed = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 1))
        )
        assert noticed["authoring_stage_notice"] == (
            broker_module._TIME_ONLY_CONVERGE_NOTICE
        )
        now[0] = 70.0
        urgent = _payload(forward_request_from_env(_request("list_draft_files", {}, 2)))
        assert urgent["authoring_stage_notice"] == (
            broker_module._TIME_ONLY_URGENT_NOTICE
        )
        after = _payload(
            forward_request_from_env(_request("read_generation_guide", {}, 3))
        )
        assert after["status"] == "ok"
        assert "stage" not in after
