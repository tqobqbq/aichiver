from __future__ import annotations

import json
from pathlib import Path

import pytest

from webarchiver.site_ai.model_visibility import (
    audit_codex_rollout,
    audit_model_visible_value,
    model_boundary_forbidden_values,
)


@pytest.mark.parametrize(
    "text",
    (
        "https://example.test/item?token=[redacted]",
        "https://example.test/item?token=<redacted>",
        'token="[redacted]"',
        'token="<redacted>"',
        "password='[redacted]'",
        '{"token": "[redacted]"}',
    ),
)
def test_exact_fixed_credential_redaction_placeholder_is_allowed(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0
    assert audit["category_counts"] == {}


@pytest.mark.parametrize(
    "text",
    (
        "https://example.test/item?token=[redacted]actual",
        "https://example.test/item?token=<redacted>actual",
        'token="[redacted]actual"',
        "password='prefix[redacted]'",
        '{"token": "[redacted]-secret"}',
    ),
)
def test_mixed_credential_redaction_placeholder_is_still_blocked(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is False
    assert audit["violation_count"] >= 1
    assert audit["category_counts"] == {
        "credential_or_connection_string": audit["violation_count"]
    }
    assert "actual" not in repr(audit)
    assert "prefix" not in repr(audit)
    assert "secret" not in repr(audit)


def test_proxy_pool_boolean_control_is_not_treated_as_an_endpoint() -> None:
    forbidden = model_boundary_forbidden_values(
        {"WEBARCHIVER_PROXY_POOL_ENABLED": "true"}
    )

    assert "proxy_endpoint" not in forbidden
    assert audit_model_visible_value(
        "expect_media=true and passive_discovery_disabled=true",
        forbidden_values=forbidden,
    )["passed"] is True


def test_concrete_proxy_environment_value_remains_forbidden() -> None:
    endpoint = "http://192.0.2.10:8080"
    forbidden = model_boundary_forbidden_values({"HTTPS_PROXY": endpoint})

    assert forbidden["proxy_endpoint"] == (endpoint,)
    audit = audit_model_visible_value(endpoint, forbidden_values=forbidden)
    assert audit["passed"] is False
    assert audit["category_counts"]["proxy_endpoint"] >= 1
    assert endpoint not in repr(audit)


def _write_rollout(codex_home: Path, session_id: str, payloads: list[object]) -> None:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(
            json.dumps({"type": "response_item", "payload": payload})
            for payload in payloads
        ),
        encoding="utf-8",
    )


def test_rollout_audit_skips_codex_owned_input_envelope(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    current_draft = "/root/projects/.webarchiver-site-ai-runtime/opaque/drafts/new"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {"type": "message", "role": "developer", "content": current_draft},
            {"type": "message", "role": "user", "content": current_draft},
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (current_draft,)},
    )

    assert audit["passed"] is True
    assert audit["checked_chars"] == 2


def test_rollout_audit_still_blocks_assistant_and_tool_output(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    forbidden_path = "/root/projects/aichiver/private"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {"type": "message", "role": "assistant", "content": forbidden_path},
            {"type": "function_call_output", "output": forbidden_path},
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 2
