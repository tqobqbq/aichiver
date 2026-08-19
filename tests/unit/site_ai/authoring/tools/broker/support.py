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

from aichiver.execution_gates.context import bind_execution_scope
from aichiver.site_ai.authoring.audit import project_sealed_authoring_audit
from aichiver.site_ai.authoring.generation import reference as agent_reference
from aichiver.site_ai.authoring.mcp import meta as mcp_meta_module
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.review import paths as review_paths
from aichiver.site_ai.authoring.tools import context as tool_context
from aichiver.site_ai.authoring.tools import live_exploration as tool_live_exploration
from aichiver.site_ai.authoring.tools import live_fetch as tool_live_fetch
from aichiver.site_ai.authoring.tools.broker import (
    FRESH_AUTHORING_CAPABILITY_PROFILE,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    forward_request_from_env,
)
from aichiver.site_ai.authoring.tools.broker import audit as audit_module
from aichiver.site_ai.authoring.tools.broker import broker as broker_module
from aichiver.site_ai.authoring.tools.broker import budget as budget_module
from aichiver.site_ai.authoring.tools.broker import models as capabilities_module
from aichiver.site_ai.authoring.tools.broker import stage_gate as stage_gate_module
from aichiver.site_ai.authoring.tools.catalog import AUTHORING_STAGE_NOTICE_POLICY
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AUTHORING_TOOL_USAGE_PROFILE,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)


__all__ = [
    "AUTHORING_CLOSURE_AUDIT_PROFILE",
    "AUTHORING_STAGE_NOTICE_POLICY",
    "AUTHORING_TOOL_USAGE_PROFILE",
    "AuthoringToolBroker",
    "AuthoringToolBrokerError",
    "BROKER_SOCKET_ENV",
    "BROKER_TOKEN_ENV",
    "Event",
    "FRESH_AUTHORING_CAPABILITY_PROFILE",
    "Path",
    "SimpleNamespace",
    "ThreadPoolExecutor",
    "VALIDATION_REVISION_CAPABILITY_PROFILE",
    "_assert_terminal_next_action",
    "_failed_stage_response",
    "_payload",
    "_request",
    "_stage_test_broker",
    "_successful_stage_response",
    "agent_reference",
    "audit_model_visible_value",
    "audit_module",
    "bind_execution_scope",
    "broker_module",
    "budget_module",
    "capabilities_module",
    "contextmanager",
    "current_thread",
    "forward_request_from_env",
    "json",
    "mcp_meta_module",
    "project_sealed_authoring_audit",
    "pytest",
    "replace",
    "review_paths",
    "sha256",
    "stage_gate_module",
    "tool_context",
    "tool_live_exploration",
    "tool_live_fetch",
]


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
            "def route(ctx, url):\n    return object()\n",
            encoding="utf-8",
        )
        (package / "lifecycle.py").write_text(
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
            tool_call_limit=tool_call_limit,
            wall_time_limit_seconds=wall_time_limit_seconds,  # type: ignore[arg-type]
            stage_clock=stage_clock,  # type: ignore[arg-type]
            usage_binding="stage-budget-test",
            capability_profile=capability_profile,
        ),
        package,
        database_scopes,
    )
