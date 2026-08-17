from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

from webarchiver.site_ai.model_visibility import (
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
    audit_model_visible_model_authored_source_tree,
    audit_model_visible_model_authored_source_value,
    audit_model_visible_source_value,
    audit_model_visible_value,
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
    redact_model_visible_credential_assignment_values,
)


def _assert_audit_count_conservation(audit: dict[str, object]) -> None:
    assert audit["violation_count"] == sum(audit["category_counts"].values())
    assert audit["violation_count"] == sum(audit["detector_counts"].values())
    assert audit["checked_sources"] == sum(audit["source_class_counts"].values())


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
        'token="[redacted]"opaqueTail',
        "password=None opaqueTail",
    ),
)
def test_safe_credential_placeholder_requires_complete_rhs_boundary(text: str) -> None:
    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(text)

    assert redacted == text
    assert count == 0
    assert ambiguous is True


def test_credential_assignment_value_redaction_preserves_surrounding_source() -> None:
    source = (
        "secret=e;password=client.current();" "token=null;const keep='route evidence';"
    )

    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        source
    )

    assert redacted == (
        "secret=[redacted];password=[redacted];"
        "token=null;const keep='route evidence';"
    )
    assert count == 2
    assert ambiguous is False
    assert audit_model_visible_value(redacted)["passed"] is True


def test_credential_assignment_value_redaction_preserves_quote_style() -> None:
    source = "token=\"synthetic-private-value\";password='another-private-value'"

    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        source
    )

    assert redacted == "token=\"[redacted]\";password='[redacted]'"
    assert count == 2
    assert ambiguous is False
    assert audit_model_visible_value(redacted)["passed"] is True


def test_credential_assignment_value_redaction_keeps_proven_contextvar_handle() -> None:
    source = (
        "import contextvars\n"
        'scope = contextvars.ContextVar("scope")\n'
        "token = scope.set(value);"
    )

    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        source
    )

    assert redacted == source
    assert count == 0
    assert ambiguous is False


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        (
            "Authorization: Bearer opaqueBearerValue0123456789",
            "Authorization: [redacted]",
        ),
        (
            "authorization=Basic YWxpY2U6c3ludGhldGlj=",
            "authorization=[redacted]",
        ),
    ),
)
def test_credential_assignment_redacts_complete_authorization_value(
    source: str,
    expected: str,
) -> None:
    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        source
    )

    assert redacted == expected
    assert count == 1
    assert ambiguous is False
    assert audit_model_visible_value(redacted)["passed"] is True


@pytest.mark.parametrize(
    "source",
    (
        'token=build("opaqueCredentialTail")',
        r'{"token":"prefix\"remainingSyntheticValue"}',
        '{"token":"prefix\'remainingSyntheticValue"}',
        'token="[redacted]"opaqueTail',
        'token=[redacted]"quoteEnvelopeTail"',
        'token=guardValue&&"secondOpaqueCredential"',
        "token=guardValue}opaqueTail",
        "token=guardValue]opaqueTail",
        'token=client\n.current("crossLineOpaqueCredential")',
        'token="unterminatedSyntheticCredential',
        "token='unterminatedSyntheticCredential",
        r"token=\escapedSyntheticCredential",
        "token=\ncrossLineSyntheticCredential",
        "token\\\n=crossLineSyntheticCredential",
        "obj.token\\\n=crossLineSyntheticCredential",
        "Authorization: Bearer firstOpaqueValue secondOpaqueValue",
        "Authorization: Bearer firstOpaqueValue\nsecondOpaqueValue",
        "Authorization:\nBearer crossLineOpaqueValue",
        "Authorization\\\n: Bearer crossLineOpaqueValue",
    ),
)
def test_credential_assignment_redaction_leaves_ambiguous_rhs_for_hard_gate(
    source: str,
) -> None:
    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        source
    )

    assert redacted == source
    assert count == 0
    assert ambiguous is True


@pytest.mark.parametrize(
    "text",
    (
        "token = None",
        "password=null",
        "self.secret = None",
    ),
)
def test_value_free_and_contextvar_reset_handle_assignments_are_allowed(
    text: str,
) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


@pytest.mark.parametrize(
    "text",
    (
        (
            "import contextvars\n"
            'scope = contextvars.ContextVar("scope", default=None)\n'
            "token = scope.set(value)\n"
        ),
        (
            "from contextvars import ContextVar as CV\n"
            'scope = CV("scope")\n'
            "self.token = scope.set(None)\n"
        ),
        (
            "const content = `import contextvars\n"
            '_SHARED_RPC = contextvars.ContextVar("rpc", default=None)\n'
            'token = _SHARED_RPC.set({"encoded": 0})\n`;'
        ),
        (
            "const content = String.raw`import contextvars\n"
            '_SHARED_RPC = contextvars.ContextVar("rpc", default=None)\n'
            'token = _SHARED_RPC.set({"encoded": 0})\n`;'
        ),
    ),
)
def test_proven_contextvar_reset_handle_assignments_are_allowed(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0
    assert audit["category_counts"] == {}


def test_proven_contextvar_inside_prefixed_json_tool_output_is_allowed() -> None:
    source = (
        "import contextvars\n"
        'scope = contextvars.ContextVar("scope")\n'
        "token = scope.set(value)\n"
    )
    output = {
        "output": [
            {
                "text": (
                    "Warning: bounded tool projection\n\n"
                    + json.dumps(
                        {
                            "status": "ok",
                            "items": [{"path": "scope.py", "content": source}],
                        }
                    )
                )
            }
        ]
    }

    audit = audit_model_visible_value(output)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0
    assert audit["category_counts"] == {}


def test_proven_contextvar_can_cover_later_rollout_patch_fragments() -> None:
    visible_items = [
        {
            "content": (
                "import contextvars\n"
                '_requested_scope = contextvars.ContextVar("scope")\n'
            )
        },
        {
            "input": (
                "const replacements = [[`old`, "
                "`token = _requested_scope.set(value)\n`]];"
            )
        },
    ]

    audit = audit_model_visible_value(visible_items)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


def test_contextvar_proof_survives_a_draft_chunk_ending_mid_statement() -> None:
    visible_items = [
        (
            "import contextvars\n"
            '_requested_scope = contextvars.ContextVar("scope")\n'
            "def unfinished(\n"
        ),
        "token = _requested_scope.set(value)\n",
    ]

    audit = audit_model_visible_value(visible_items)

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


def test_python_prefix_probe_suppresses_invalid_escape_syntax_warning() -> None:
    source = r'value = "\/"' + "\n"

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        audit = audit_model_visible_value(source)

    assert audit["passed"] is True
    syntax_warnings = [
        (str(item.filename), item.lineno, str(item.message))
        for item in caught
        if item.category is SyntaxWarning
    ]
    assert syntax_warnings == []


def test_cross_item_contextvar_proof_is_revoked_by_rebinding() -> None:
    visible_items = [
        ("import contextvars\n" '_requested_scope = contextvars.ContextVar("scope")\n'),
        "_requested_scope = secret_store\n",
        "token = _requested_scope.set(value)\n",
    ]

    audit = audit_model_visible_value(visible_items)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_null_assignment_remains_safe_inside_serialized_model_payload() -> None:
    audit = audit_model_visible_value({"content": "token = None\nnext_step()"})

    assert audit["passed"] is True
    assert audit["violation_count"] == 0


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


@pytest.mark.parametrize(
    "text",
    (
        "if parts.password:\n    return None",
        "while request.token:\n    advance()",
        "allowed = state.authorization and ready",
    ),
)
def test_credential_named_attribute_reads_are_not_assignments(text: str) -> None:
    assert audit_model_visible_value(text)["passed"] is True


@pytest.mark.parametrize(
    "text",
    (
        'password="visible-value"',
        'self.password="visible-value"',
        'request.api_key="visible-value"',
        '{"token": "visible-value"}',
    ),
)
def test_credential_literal_assignments_remain_blocked(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


@pytest.mark.parametrize(
    "text",
    (
        "token = load_secret()",
        'token = os.environ["SERVICE_TOKEN"]',
        "token = request_context.set(scope)",
        'token = _SECRET_STORE.set("visible-value")',
        (
            "import contextvars\n"
            'scope = contextvars.ContextVar("scope")\n'
            "scope = secret_store\n"
            "token = scope.set(value)\n"
        ),
        "self.password = resolve_password()",
    ),
)
def test_credential_dynamic_assignments_remain_blocked(text: str) -> None:
    audit = audit_model_visible_value(text)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_proven_contextvar_does_not_hide_exact_or_formatted_secret() -> None:
    source = (
        "import contextvars\n"
        'scope = contextvars.ContextVar("scope")\n'
        'token = scope.set("sk-abcdefghijklmnopqrstuvwxyz")\n'
    )

    audit = audit_model_visible_value(
        source,
        forbidden_values={
            "credential_or_connection_string": ("abcdefghijklmnopqrstuvwxyz",)
        },
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 2


def test_proxy_pool_boolean_control_is_not_treated_as_an_endpoint() -> None:
    forbidden = model_boundary_forbidden_values(
        {"WEBARCHIVER_PROXY_POOL_ENABLED": "true"}
    )

    assert "proxy_endpoint" not in forbidden
    assert (
        audit_model_visible_value(
            "expect_media=true and passive_discovery_disabled=true",
            forbidden_values=forbidden,
        )["passed"]
        is True
    )


def test_concrete_proxy_environment_value_remains_forbidden() -> None:
    endpoint = "http://192.0.2.10:8080"
    forbidden = model_boundary_forbidden_values({"HTTPS_PROXY": endpoint})

    assert forbidden["proxy_endpoint"] == (endpoint,)
    audit = audit_model_visible_value(endpoint, forbidden_values=forbidden)
    assert audit["passed"] is False
    assert audit["category_counts"]["proxy_endpoint"] >= 1
    assert endpoint not in repr(audit)


def test_stream_token_budget_controls_are_not_credential_values() -> None:
    budget_controls = {
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS": ("12000000"),
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS": (
            "1000000"
        ),
    }
    forbidden = model_boundary_forbidden_values(budget_controls)

    assert "credential_or_connection_string" not in forbidden
    assert (
        audit_model_visible_value(
            "MAX_CONTENT_CHARS = 1000000",
            forbidden_values=forbidden,
        )["passed"]
        is True
    )

    forbidden = model_boundary_forbidden_values(
        {
            **budget_controls,
            "SERVICE_TOKEN": "1000000",
        }
    )

    assert forbidden["credential_or_connection_string"] == ("1000000",)
    assert (
        audit_model_visible_value("1000000", forbidden_values=forbidden)["passed"]
        is False
    )


@pytest.mark.parametrize(
    "value",
    (
        "/root/.agents/skills/paper-ops/SKILL.md",
        "/root/.codex/RTK.md",
        "/root/.nvm/versions/node/current/bin/codex",
        "/home/operator/.codex/sessions/rollout.jsonl",
    ),
)
def test_model_visible_audit_rejects_cli_home_paths(value: str) -> None:
    audit = audit_model_visible_value(value)

    assert audit["passed"] is False
    assert audit["category_counts"] == {"host_path": 1}


def test_source_audit_allows_code_syntax_but_keeps_real_leaks_blocked() -> None:
    source = (
        'DATABASE_URL = "postgresql://disabled:disabled@127.0.0.1:1/db"\n'
        'password = "example"\n'
        'marker = "webarchiver-site-ai-runtime"\n'
    )

    assert audit_model_visible_source_value(source)["passed"] is True
    assert audit_model_visible_source_value("/root/.codex/RTK.md")["passed"] is False
    endpoint = "http://192.0.2.10:8080"
    exact = audit_model_visible_source_value(
        endpoint,
        forbidden_values={"proxy_endpoint": (endpoint,)},
    )
    assert exact["passed"] is False
    assert exact["category_counts"]["proxy_endpoint"] >= 1


def test_url_userinfo_detector_ignores_angle_bracket_placeholders() -> None:
    # Codex CLI documentation templates surfaced in a tool output, e.g.
    # ``plugin://<plugin-name>@<marketplace-name>``, use angle-bracket
    # placeholders and are not credentials; a concrete userinfo authority is.
    placeholder = (
        "mention target such as app://<connector-id> or "
        "plugin://<plugin-name>@<marketplace-name> when type is set"
    )
    audit = audit_model_visible_value(placeholder)
    assert audit["passed"] is True
    assert "url_userinfo" not in audit["detector_counts"]

    real = "connect scheme://reader:private@host.example/path once"
    blocked = audit_model_visible_value(real)
    assert blocked["passed"] is False
    assert blocked["detector_counts"]["url_userinfo"] >= 1


def test_model_authored_source_allows_ordinary_pagination_token_assignments() -> None:
    source = (
        "token = page.get(next_page)\n"
        "token = cursor\n"
        "self.token = resolve_cursor()\n"
        "token = state.next_token\n"
    )

    authored = audit_model_visible_model_authored_source_value(source)
    strict = audit_model_visible_value(source)

    assert authored["passed"] is True
    assert authored["category_counts"] == {}
    assert authored["detector_counts"] == {}
    assert authored["source_class_counts"] == {"model_authored_source": 1}
    assert strict["passed"] is False
    assert strict["category_counts"] == {"credential_or_connection_string": 4}
    assert strict["detector_counts"] == {"credential_assignment": 4}
    assert strict["source_class_counts"] == {"strict": 1}
    _assert_audit_count_conservation(authored)
    _assert_audit_count_conservation(strict)


@pytest.mark.parametrize(
    ("source", "forbidden_values", "expected_detector"),
    (
        (
            "opaque-exact-host-secret-7d92a5",
            {"credential_or_connection_string": ("opaque-exact-host-secret-7d92a5",)},
            "exact_forbidden_literal",
        ),
        ("proxy http://127.0.0.1:20171", None, "proxy_endpoint"),
        (
            "postgresql://reader:private@db.example.test/site",
            None,
            "database_dsn",
        ),
        ("sk-abcdefghijklmnopqrstuvwxyz012345", None, "secret_signature"),
        (
            "https://reader:private@example.test/items",
            None,
            "url_userinfo",
        ),
        (
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
            None,
            "authorization_scheme",
        ),
        ("/root/.codex/private/session.jsonl", None, "host_path"),
        (
            ".webarchiver-site-ai-runtime/private-run",
            None,
            "prior_workspace_or_evaluation",
        ),
    ),
)
def test_model_authored_source_keeps_concrete_sensitive_detectors_strict(
    source: str,
    forbidden_values,
    expected_detector: str,
) -> None:
    audit = audit_model_visible_model_authored_source_value(
        source,
        forbidden_values=forbidden_values,
    )

    assert audit["passed"] is False
    assert audit["detector_counts"][expected_detector] >= 1
    assert audit["source_class_counts"] == {"model_authored_source": 1}
    assert source not in repr(audit)
    assert not {"value", "snippet", "hash", "path", "call_id"} & set(audit)
    _assert_audit_count_conservation(audit)


def test_model_authored_source_tree_relaxes_only_file_bodies(tmp_path) -> None:
    draft = tmp_path / "draft"
    draft.mkdir()
    (draft / "plans.py").write_text(
        "token = page.get(next_page)\n",
        encoding="utf-8",
    )

    ordinary = audit_model_visible_model_authored_source_tree(draft)

    assert ordinary["passed"] is True
    assert ordinary["source_class_counts"] == {"model_authored_source": 1}

    marker = "postgresql://user:pass@db.example.invalid/site"
    (draft / "extract.py").write_text(marker, encoding="utf-8")

    blocked = audit_model_visible_model_authored_source_tree(
        draft,
        forbidden_values={"database_or_environment_connection": (marker,)},
    )

    assert blocked["passed"] is False
    assert blocked["detector_counts"]["exact_forbidden_literal"] >= 1
    assert blocked["detector_counts"]["database_dsn"] >= 1
    _assert_audit_count_conservation(blocked)


@pytest.mark.parametrize(
    ("content", "allowed", "category", "expected_detector"),
    (
        (
            "proxy=http://198.51.100.7:54321",
            "proxy=http",
            "proxy_endpoint",
            "proxy_endpoint",
        ),
        (
            "postgresql://user:pass@db.example.invalid/site",
            "postgresql",
            "database_or_environment_connection",
            "database_dsn",
        ),
        (
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
            "Authorization: Bearer",
            "credential_or_connection_string",
            "authorization_scheme",
        ),
        (
            "/root/.codex/private/session.jsonl",
            ".codex",
            "host_path",
            "host_path",
        ),
    ),
)
def test_allowed_substring_cannot_hide_sensitive_source_tree(
    tmp_path,
    content: str,
    allowed: str,
    category: str,
    expected_detector: str,
) -> None:
    draft = tmp_path / "draft"
    draft.mkdir()
    (draft / "plans.py").write_text(content, encoding="utf-8")

    audit = audit_model_visible_model_authored_source_tree(
        draft,
        allowed_literals=(allowed,),
        forbidden_values={category: (content,)},
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"][expected_detector] >= 1
    _assert_audit_count_conservation(audit)


def test_model_visibility_diagnostics_merge_without_losing_counts_or_classes() -> None:
    exact = "opaque-exact-host-secret-4d6c9a"
    merged = merge_model_visibility_audits(
        audit_model_visible_model_authored_source_value("token = next_cursor"),
        audit_model_visible_value("token=live_page_value"),
        audit_model_visible_model_authored_source_value(
            exact,
            forbidden_values={
                "credential_or_connection_string": (exact,),
            },
        ),
    )

    assert merged["passed"] is False
    assert merged["source_class_counts"] == {
        "model_authored_source": 2,
        "strict": 1,
    }
    assert exact not in repr(merged)
    _assert_audit_count_conservation(merged)


def test_allowed_literals_cover_only_explicit_anonymous_cli_roots() -> None:
    workspace = "/workspace/site-ai-current"
    codex_home = "/workspace/codex-home"
    helper = "/opt/codex/bin/codex"
    visible_bootstrap = {
        "cwd": workspace,
        "skill": f"{codex_home}/skills/.system/example/SKILL.md",
        "arg0": f"{codex_home}/tmp/arg0/codex-arg0",
        "helper": helper,
    }

    allowed = audit_model_visible_value(
        visible_bootstrap,
        forbidden_values={"host_path": (workspace, codex_home, helper)},
        allowed_literals=(workspace, codex_home, helper),
    )
    leaked_repo = audit_model_visible_value(
        {**visible_bootstrap, "repo": "/root/projects/aichiver/private"},
        forbidden_values={"host_path": (workspace, codex_home, helper)},
        allowed_literals=(workspace, codex_home, helper),
    )

    assert allowed["passed"] is True
    assert leaked_repo["passed"] is False
    assert leaked_repo["category_counts"]["host_path"] >= 1


@pytest.mark.parametrize(
    ("text", "allowed", "forbidden_values", "expected_detectors"),
    (
        (
            "proxy=http://198.51.100.7:54321",
            "proxy=http",
            {"proxy_endpoint": ("http://198.51.100.7:54321",)},
            {"exact_forbidden_literal", "proxy_endpoint"},
        ),
        (
            "postgresql://user:pass@db.example.invalid/site",
            "postgresql",
            {
                "database_or_environment_connection": (
                    "postgresql://user:pass@db.example.invalid/site",
                )
            },
            {"database_dsn", "exact_forbidden_literal", "url_userinfo"},
        ),
        (
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
            "Authorization: Bearer",
            {
                "credential_or_connection_string": (
                    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
                )
            },
            {"credential_assignment", "exact_forbidden_literal"},
        ),
        (
            "token=unredacted-value",
            "token",
            None,
            {"credential_assignment"},
        ),
    ),
)
def test_allowed_substring_cannot_hide_sensitive_detector(
    text: str,
    allowed: str,
    forbidden_values,
    expected_detectors: set[str],
) -> None:
    audit = audit_model_visible_value(
        text,
        allowed_literals=(allowed,),
        forbidden_values=forbidden_values,
    )

    assert audit["passed"] is False
    assert expected_detectors <= set(audit["detector_counts"])
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("category", "value"),
    (
        ("proxy_endpoint", "http://198.51.100.7:54321"),
        (
            "database_or_environment_connection",
            "postgresql://user:pass@db.example.invalid/site",
        ),
        (
            "credential_or_connection_string",
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
        ),
    ),
)
def test_allowed_full_sensitive_value_cannot_override_exact_forbidden(
    category: str,
    value: str,
) -> None:
    audit = audit_model_visible_value(
        value,
        allowed_literals=(value,),
        forbidden_values={category: (value,)},
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    _assert_audit_count_conservation(audit)


def test_allowed_code_owned_host_path_still_exempts_path_only() -> None:
    workspace = "/workspace/site-ai-current"

    audit = audit_model_visible_value(
        {"cwd": workspace, "draft": f"{workspace}/drafts/current"},
        allowed_literals=(workspace,),
        forbidden_values={"host_path": (workspace,)},
    )

    assert audit["passed"] is True
    assert audit["category_counts"] == {}
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("text", "allowed", "expected_detector"),
    (
        (
            "/root/.codex/private/session.jsonl",
            ".codex",
            "host_path",
        ),
        (
            ".webarchiver-site-ai-runtime/private-run",
            "webarchiver-site-ai-runtime",
            "prior_workspace_or_evaluation",
        ),
    ),
)
def test_non_path_allowed_literal_cannot_hide_host_or_prior_detector(
    text: str,
    allowed: str,
    expected_detector: str,
) -> None:
    audit = audit_model_visible_value(text, allowed_literals=(allowed,))

    assert audit["passed"] is False
    assert audit["detector_counts"][expected_detector] >= 1
    _assert_audit_count_conservation(audit)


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


def _write_rollout_events(
    codex_home: Path,
    session_id: str,
    events: list[object],
) -> Path:
    session_root = codex_home / "sessions/2026/07/25"
    session_root.mkdir(parents=True)
    rollout = session_root / f"rollout-2026-07-25T13-39-19-{session_id}.jsonl"
    rollout.write_text(
        "\n".join(json.dumps(event) for event in events),
        encoding="utf-8",
    )
    return rollout


@pytest.mark.parametrize("session_id", (None, "", "  "))
def test_rollout_audit_allows_empty_session_when_model_never_started(
    tmp_path,
    session_id,
) -> None:
    audit = audit_codex_rollout(tmp_path / "missing-codex-home", session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}
    assert audit["checked_sources"] == 0
    assert audit["checked_chars"] == 0


@pytest.mark.parametrize("session_id", (None, "", "not-a-session-uuid"))
def test_rollout_audit_requires_canonical_session_for_completed_model_attempt(
    tmp_path,
    session_id,
) -> None:
    audit = audit_codex_rollout(
        tmp_path / "missing-codex-home",
        session_id,
        required=True,
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"scan_unavailable": 1}
    assert audit["checked_sources"] == 0


def test_rollout_audit_fails_closed_when_canonical_storage_is_missing(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    codex_home_without_sessions = tmp_path / "codex-home-without-sessions"
    codex_home_without_sessions.mkdir()
    codex_home_without_rollout = tmp_path / "codex-home-without-rollout"
    (codex_home_without_rollout / "sessions").mkdir(parents=True)

    audits = (
        audit_codex_rollout(None, session_id),
        audit_codex_rollout(tmp_path / "missing-codex-home", session_id),
        audit_codex_rollout(codex_home_without_sessions, session_id),
        audit_codex_rollout(codex_home_without_rollout, session_id),
    )

    for audit in audits:
        assert audit["passed"] is False
        assert audit["category_counts"] == {"scan_unavailable": 1}
        assert audit["checked_sources"] == 0
        assert audit["checked_chars"] == 0


def test_rollout_audit_requires_exactly_one_canonical_rollout(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(tmp_path, session_id, [{"type": "message", "text": "safe"}])
    second_root = tmp_path / "sessions/2026/07/26"
    second_root.mkdir(parents=True)
    second_rollout = second_root / f"rollout-2026-07-26T13-39-19-{session_id}.jsonl"
    second_rollout.write_text(
        json.dumps(
            {
                "type": "response_item",
                "payload": {"type": "message", "text": "safe"},
            }
        ),
        encoding="utf-8",
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["category_counts"] == {"scan_unavailable": 1}
    assert audit["checked_sources"] == 0


def test_rollout_audit_blocks_codex_bootstrap_input_envelope(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    runtime_id = "5cf691c44cc945e684551319dc5c514a"
    runtime_root = f"/root/projects/.webarchiver-site-ai-runtime/{runtime_id}"
    current_draft = f"{runtime_root}/agent-runs/current/drafts/new"
    codex_home = f"{runtime_root}/agent-runs/current/codex-home"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "message",
                "role": "system",
                "content": "/root/projects/aichiver/private-bootstrap",
            },
            {
                "type": "message",
                "role": "developer",
                "content": (
                    f"skill file: {codex_home}/skills/.system/example/SKILL.md"
                ),
            },
            {
                "type": "message",
                "role": "user",
                "content": (f"cwd={current_draft}; temp={codex_home}/tmp/arg0/private"),
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={
            "host_path": (current_draft, codex_home),
            "prior_workspace_or_evaluation": (runtime_id,),
        },
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 4
    assert audit["category_counts"]["prior_workspace_or_evaluation"] >= 1
    assert runtime_id not in repr(audit)
    assert current_draft not in repr(audit)


def test_rollout_audit_ignores_internal_state_rows_not_sent_to_model(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    internal_path = "/root/projects/aichiver/internal-recorder-only"
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {"type": "session_meta", "payload": {"cwd": internal_path}},
            {
                "type": "world_state",
                "payload": {"state": {"environments": {"cwd": internal_path}}},
            },
            {
                "type": "turn_context",
                "payload": {"workspace_roots": [internal_path]},
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": "safe",
                },
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (internal_path,)},
    )

    assert audit["passed"] is True
    assert audit["checked_chars"] > 2


def test_rollout_audit_fails_closed_without_response_items(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout_events(
        tmp_path,
        session_id,
        [{"type": "session_meta", "payload": {"cwd": "/anonymous"}}],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["category_counts"] == {"scan_unavailable": 1}
    assert audit["checked_sources"] == 0
    assert audit["checked_chars"] == 0


def test_rollout_audit_fails_closed_on_any_malformed_jsonl_line(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    rollout = _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": "/root/projects/aichiver/private",
                },
            }
        ],
    )
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write("\n{malformed-json")

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": ("/root/projects/aichiver/private",)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["scan_unavailable"] == 1
    assert audit["category_counts"]["host_path"] >= 1


def test_rollout_audit_ignores_response_item_recorder_metadata(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    internal_path = "/root/projects/aichiver/internal-passthrough-only"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "message",
                "role": "assistant",
                "content": "safe",
                "internal_chat_message_metadata_passthrough": {
                    "debug_path": internal_path,
                },
            },
            {
                "type": "reasoning",
                "summary": ["safe"],
                "encrypted_content": internal_path,
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (internal_path,)},
    )

    assert audit["passed"] is True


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


def test_rollout_allowed_substring_cannot_hide_complete_dsn(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    marker = "postgresql://user:pass@db.example.invalid/site"
    _write_rollout(
        tmp_path,
        session_id,
        [{"type": "message", "role": "assistant", "content": marker}],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        allowed_literals=("postgresql",),
        forbidden_values={"database_or_environment_connection": (marker,)},
        required=True,
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"]["database_dsn"] >= 1
    assert audit["detector_counts"]["url_userinfo"] >= 1
    _assert_audit_count_conservation(audit)


def test_rollout_audit_splits_host_proven_model_authored_source(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = (
        "# topic: マリア様がみてる\n"
        "token = page.get(next_page)\n"
        "token = cursor\n"
        "self.token = resolve_cursor()\n"
        "token = state.next_token\n"
    )
    arguments = {
        "files": [
            {
                "path": "plans.py",
                "content": source,
                "expected_sha256": "absent",
            }
        ]
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "mutation-call",
                    "output": "mutation accepted",
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}
    assert audit["source_class_counts"] == {
        "model_authored_source": 1,
        "strict": 2,
    }
    _assert_audit_count_conservation(audit)


def test_rollout_audit_splits_host_proven_patch_fragments(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    arguments = {
        "files": [
            {
                "path": "plans.py",
                "expected_sha256": "a" * 64,
                "replacements": [
                    {
                        "old": "token = cursor",
                        "new": "token = page.get(next_page)",
                    }
                ],
            }
        ]
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "patch-call",
                    "input": (
                        "await tools.mcp__webarchiver__patch_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "patch_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["source_class_counts"] == {
        "model_authored_source": 1,
        "strict": 2,
    }
    _assert_audit_count_conservation(audit)


def test_rollout_model_source_split_does_not_mask_concrete_connection(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "DATABASE_URL=postgresql://reader:private@db.example.test/site"
    arguments = {"files": [{"path": "plans.py", "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["detector_counts"]["database_dsn"] >= 1
    assert audit["detector_counts"]["url_userinfo"] >= 1
    assert source not in repr(audit)
    _assert_audit_count_conservation(audit)


def test_rollout_model_source_keeps_same_assistant_and_live_output_strict(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = page.get(next_page)"
    arguments = {
        "files": [{"path": "plans.py", "content": source}],
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": source,
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "live-fetch-call",
                    "output": source,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 2
    _assert_audit_count_conservation(audit)


def test_rollout_model_source_keeps_mutation_metadata_strict(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    forbidden_path = "/root/.codex/private/plans.py"
    arguments = {
        "files": [
            {
                "path": forbidden_path,
                "content": "token = page.get(next_page)",
            }
        ],
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "mutation-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Err": {"status": "error"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1
    assert forbidden_path not in repr(audit)
    _assert_audit_count_conservation(audit)


def test_rollout_same_source_text_in_metadata_remains_strict(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = cursor"
    arguments = {"files": [{"path": source, "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "same-text-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"]["model_authored_source"] == 1
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("category", "marker", "source", "metadata", "hard_detector"),
    (
        (
            "credential_or_connection_string",
            "opaque-host-only-marker-7d92a5",
            "opaque-host-only-marker-7d92a5",
            "opaque-host-only-marker-7d92a5",
            "exact_forbidden_literal",
        ),
        (
            "proxy_endpoint",
            "http://198.51.100.7:54321",
            "http://198.51.100.7:54321",
            "http://198.51.100.7:54321",
            "exact_forbidden_literal",
        ),
        (
            "proxy_endpoint",
            "http://198.51.100.7:54321",
            "proxy=http",
            "proxy=http://198.51.100.7:54321",
            "proxy_endpoint",
        ),
        (
            "database_or_environment_connection",
            "postgresql://user:pass@db.example.invalid/site",
            "postgresql",
            "postgresql://user:pass@db.example.invalid/site",
            "database_dsn",
        ),
        (
            "database_or_environment_connection",
            "postgresql://same:same@db.example.invalid/site",
            "postgresql://same:same@db.example.invalid/site",
            "postgresql://same:same@db.example.invalid/site",
            "database_dsn",
        ),
        (
            "host_path",
            "/root/.codex/private/session.jsonl",
            "/root/.codex/private/session.jsonl",
            "/root/.codex/private/session.jsonl",
            "host_path",
        ),
    ),
)
def test_rollout_source_value_cannot_hide_strict_metadata(
    tmp_path,
    category: str,
    marker: str,
    source: str,
    metadata: str,
    hard_detector: str,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    arguments = {"files": [{"path": metadata, "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "overlap-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Ok": {"status": "ok"}},
                },
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={category: (marker,)},
        required=True,
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"][hard_detector] >= 1
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("invocation", "result", "expected_relaxed"),
    (
        (
            {
                "server": "webarchiver",
                "tool": "write_draft_files",
            },
            {"Err": {"status": "error"}},
            True,
        ),
        (
            {"tool": "other__write_draft_files"},
            {"Ok": {"status": "ok"}},
            False,
        ),
    ),
)
def test_rollout_host_proven_failed_mutation_relaxes_only_source(
    tmp_path,
    invocation: dict[str, object],
    result: dict[str, object],
    expected_relaxed: bool,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = cursor"
    arguments = {"files": [{"path": "plans.py", "content": source}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "failed-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {**invocation, "arguments": arguments},
                    "result": result,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is expected_relaxed
    if expected_relaxed:
        assert audit["source_class_counts"] == {
            "model_authored_source": 1,
            # One strict scan covers the custom-call envelope/metadata and a
            # second covers the projected arguments after the source leaf is
            # removed.  The rejected result is never granted source status.
            "strict": 2,
        }
    else:
        assert audit["detector_counts"]["credential_assignment"] >= 1
        assert audit["source_class_counts"] == {"strict": 1}
    _assert_audit_count_conservation(audit)


def test_rollout_failed_mutation_result_and_extra_metadata_remain_strict(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = cursor"
    strict_marker = "password=unredacted-result-value"
    arguments = {
        "files": [{"path": "plans.py", "content": source}],
        "metadata": strict_marker,
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "failed-call",
                    "input": (
                        "await tools.mcp__webarchiver__write_draft_files("
                        f"{json.dumps(arguments)});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "write_draft_files",
                        "arguments": arguments,
                    },
                    "result": {"Err": {"message": strict_marker}},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "failed-call",
                    "output": strict_marker,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["source_class_counts"]["model_authored_source"] == 1
    assert audit["detector_counts"]["credential_assignment"] >= 2
    _assert_audit_count_conservation(audit)


def test_rollout_unproven_mutation_input_remains_strict(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    source = "token = page.get(next_page)"
    arguments = {"files": [{"path": "plans.py", "content": source}]}
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "unproven-call",
                "input": (
                    "await tools.mcp__webarchiver__write_draft_files("
                    f"{json.dumps(arguments)});"
                ),
            }
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["source_class_counts"] == {"strict": 1}
    assert audit["detector_counts"]["credential_assignment"] >= 1
    _assert_audit_count_conservation(audit)


def test_rollout_audit_treats_only_host_proven_reference_results_as_source(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [
            {
                "type": "text",
                "text": "token: str; authorization=authorization",
            }
        ]
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "reference-call",
                    "input": (
                        "const value = await "
                        "tools.mcp__webarchiver__read_reference_file({});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "read_reference_file",
                    },
                    "result": {"Ok": reference_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "reference-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {
                            "type": "input_text",
                            "text": json.dumps([reference_result]),
                        },
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True


def test_rollout_audit_treats_batched_per_call_dict_results_as_source(
    tmp_path,
) -> None:
    # The unified exec wire returns one JSON block per batched MCP call, each a
    # single result object (not one block wrapping a list). Host-proven
    # reference reads must keep their trusted-source exemption in that shape, so
    # ordinary identifiers such as ``authorization`` are not misread as secrets.
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    first_result = {
        "content": [
            {"type": "text", "text": "authorization: ExecutionFence"}
        ]
    }
    second_result = {
        "content": [
            {"type": "text", "text": "self.authorization = authorization"}
        ]
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "batch-call",
                    "input": (
                        "await tools.mcp__webarchiver__read_reference_file({});"
                        "await tools.mcp__webarchiver__read_reference_file({});"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "read_reference_file",
                    },
                    "result": {"Ok": first_result},
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {
                        "server": "webarchiver",
                        "tool": "read_reference_file",
                    },
                    "result": {"Ok": second_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {"type": "input_text", "text": json.dumps(first_result)},
                        {"type": "input_text", "text": json.dumps(second_result)},
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is True
    assert audit["detector_counts"].get("credential_assignment", 0) == 0
    assert audit["source_class_counts"].get("trusted_source", 0) >= 1
    _assert_audit_count_conservation(audit)


def test_rollout_batched_dict_result_without_host_proof_remains_strict(
    tmp_path,
) -> None:
    # A per-call dict block that no successful source ``mcp_tool_call_end`` proves
    # must fail closed to the strict credential scan, exactly like the list shape.
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    unproven_result = {
        "content": [{"type": "text", "text": "token=unredacted-value"}]
    }
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "batch-call",
                    "input": "if (false) { read_reference_file({}); }",
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {
                            "type": "input_text",
                            "text": json.dumps(unproven_result),
                        },
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"].get("trusted_source", 0) == 0
    _assert_audit_count_conservation(audit)


def test_rollout_scalar_reference_output_without_host_result_remains_strict(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "unproven-reference-call",
                "input": (
                    "if (false) { " "tools.mcp__webarchiver__read_reference_file({}); }"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "unproven-reference-call",
                "output": "token=unredacted-value",
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id, required=True)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"] == {"strict": 1}
    _assert_audit_count_conservation(audit)


def test_rollout_source_can_prove_contextvar_for_later_patch_fragment(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "draft-read",
                "input": (
                    "const value = await "
                    "tools.mcp__webarchiver__read_draft_files({});"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "draft-read",
                "output": [
                    {
                        "type": "input_text",
                        "text": (
                            "import contextvars\n"
                            '_scope = contextvars.ContextVar("scope")\n'
                        ),
                    }
                ],
            },
            {
                "type": "message",
                "role": "assistant",
                "content": "token = _scope.set(value)",
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}


def test_rollout_reference_result_still_blocks_exact_sensitive_values(tmp_path) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    sensitive = "synthetic-sensitive-reference-value"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "reference-call",
                "input": (
                    "const value = await "
                    "tools.mcp__webarchiver__read_reference_file({});"
                ),
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "reference-call",
                "output": sensitive,
            },
        ],
    )

    audit = audit_codex_rollout(
        tmp_path,
        session_id,
        forbidden_values={"credential_or_connection_string": (sensitive,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"credential_or_connection_string": 1}


def test_rollout_non_reference_tool_result_keeps_strict_credential_scan(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    _write_rollout(
        tmp_path,
        session_id,
        [
            {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "fetch-call",
                "input": "await tools.mcp__webarchiver__fetch_live_url({});",
            },
            {
                "type": "custom_tool_call_output",
                "call_id": "fetch-call",
                "output": "token=unredacted-value",
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_rollout_splits_mixed_exec_results_using_host_mcp_provenance(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [{"type": "text", "text": "token: str; authorization=authorization"}]
    }
    live_result = {"content": [{"type": "text", "text": "token=unredacted-value"}]}
    output = [
        {"type": "input_text", "text": "Script completed\n"},
        {
            "type": "input_text",
            "text": json.dumps([reference_result, live_result]),
        },
    ]
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "batch-call",
                    "input": (
                        "const values = await Promise.all(["
                        "tools.mcp__webarchiver__read_reference_file({}),"
                        "tools.mcp__webarchiver__fetch_live_url({})]);"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "read_reference_file"},
                    "result": {"Ok": reference_result},
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "fetch_live_url"},
                    "result": {"Ok": live_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": output,
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is False
    assert audit["category_counts"]["credential_or_connection_string"] >= 1


def test_rollout_splits_mixed_exec_results_without_false_positive(
    tmp_path,
) -> None:
    session_id = "019f97c8-fb92-7bb0-a07b-019237c3641b"
    reference_result = {
        "content": [{"type": "text", "text": "token: str; authorization=authorization"}]
    }
    live_result = {"content": [{"type": "text", "text": "ordinary page data"}]}
    _write_rollout_events(
        tmp_path,
        session_id,
        [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "batch-call",
                    "input": (
                        "const values = await Promise.all(["
                        "tools.mcp__webarchiver__read_reference_file({}),"
                        "tools.mcp__webarchiver__fetch_live_url({})]);"
                    ),
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "read_reference_file"},
                    "result": {"Ok": reference_result},
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_end",
                    "invocation": {"tool": "fetch_live_url"},
                    "result": {"Ok": live_result},
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "batch-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\n"},
                        {
                            "type": "input_text",
                            "text": json.dumps([reference_result, live_result]),
                        },
                    ],
                },
            },
        ],
    )

    audit = audit_codex_rollout(tmp_path, session_id)

    assert audit["passed"] is True
    assert audit["category_counts"] == {}


def test_codex_jsonl_audit_ignores_cli_owned_file_change_paths() -> None:
    current_draft = "/root/projects/.webarchiver-site-ai-runtime/opaque/drafts/new"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "id": "patch-1",
                "type": "file_change",
                "changes": [{"path": f"{current_draft}/plans.py", "kind": "update"}],
                "status": "completed",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={"host_path": (current_draft,)},
    )

    assert audit["passed"] is True
    assert audit["category_counts"] == {}


@pytest.mark.parametrize(
    "item",
    (
        {
            "type": "agent_message",
            "text": "/root/projects/aichiver/private",
        },
        {
            "type": "command_execution",
            "aggregated_output": "/root/projects/aichiver/private",
        },
        {
            "type": "mcp_tool_call",
            "result": "/root/projects/aichiver/private",
        },
        {
            "type": "file_change",
            "stderr": "/root/projects/aichiver/private",
            "changes": [],
        },
    ),
)
def test_codex_jsonl_audit_still_blocks_substantive_item_values(item) -> None:
    forbidden_path = "/root/projects/aichiver/private"
    stdout = json.dumps({"type": "item.completed", "item": item})

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1


def test_codex_jsonl_allowed_substring_cannot_hide_authorization() -> None:
    marker = "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": marker},
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        allowed_literals=("Authorization: Bearer",),
        forbidden_values={"credential_or_connection_string": (marker,)},
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"]["credential_assignment"] >= 1
    _assert_audit_count_conservation(audit)


def test_codex_jsonl_reference_result_uses_verified_source_scan() -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "name": "read_reference_file",
                "result": "token: str; authorization=authorization",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is True


def test_codex_jsonl_completed_mutation_splits_model_authored_source() -> None:
    source = "token = page.get(next_page)"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "webarchiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": source}],
                },
                "result": {"status": "ok"},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is True
    assert audit["source_class_counts"] == {
        "model_authored_source": 1,
        "strict": 1,
    }
    _assert_audit_count_conservation(audit)


def test_codex_jsonl_mutation_result_remains_strict() -> None:
    source = "token = page.get(next_page)"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "webarchiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": source}],
                },
                "result": {"status": "ok", "live_echo": source},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    _assert_audit_count_conservation(audit)


def test_codex_jsonl_same_source_text_in_metadata_remains_strict() -> None:
    source = "token = cursor"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "webarchiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": source, "content": source}],
                },
                "result": {"status": "ok"},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["detector_counts"]["credential_assignment"] >= 1
    assert audit["source_class_counts"]["model_authored_source"] == 1
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("category", "marker", "source", "metadata", "hard_detector"),
    (
        (
            "credential_or_connection_string",
            "opaque-host-only-marker-7d92a5",
            "opaque-host-only-marker-7d92a5",
            "opaque-host-only-marker-7d92a5",
            "exact_forbidden_literal",
        ),
        (
            "proxy_endpoint",
            "http://198.51.100.7:54321",
            "http://198.51.100.7:54321",
            "http://198.51.100.7:54321",
            "exact_forbidden_literal",
        ),
        (
            "proxy_endpoint",
            "http://198.51.100.7:54321",
            "proxy=http",
            "proxy=http://198.51.100.7:54321",
            "proxy_endpoint",
        ),
        (
            "database_or_environment_connection",
            "postgresql://user:pass@db.example.invalid/site",
            "postgresql",
            "postgresql://user:pass@db.example.invalid/site",
            "database_dsn",
        ),
        (
            "database_or_environment_connection",
            "postgresql://same:same@db.example.invalid/site",
            "postgresql://same:same@db.example.invalid/site",
            "postgresql://same:same@db.example.invalid/site",
            "database_dsn",
        ),
        (
            "host_path",
            "/root/.codex/private/session.jsonl",
            "/root/.codex/private/session.jsonl",
            "/root/.codex/private/session.jsonl",
            "host_path",
        ),
    ),
)
def test_codex_jsonl_source_value_cannot_hide_strict_metadata(
    category: str,
    marker: str,
    source: str,
    metadata: str,
    hard_detector: str,
) -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "webarchiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": metadata, "content": source}],
                },
                "result": {"status": "ok"},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={category: (marker,)},
    )

    assert audit["passed"] is False
    assert audit["detector_counts"]["exact_forbidden_literal"] >= 1
    assert audit["detector_counts"][hard_detector] >= 1
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("item", "expected_relaxed"),
    (
        (
            {
                "type": "mcp_tool_call",
                "status": "failed",
                "server": "webarchiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": "token = cursor"}]
                },
                "result": {"isError": True},
            },
            True,
        ),
        (
            {
                "type": "mcp_tool_call",
                "name": "other__write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": "token = cursor"}]
                },
                "result": {"status": "ok"},
            },
            False,
        ),
    ),
)
def test_codex_jsonl_host_proven_failed_mutation_relaxes_only_source(
    item: dict[str, object],
    expected_relaxed: bool,
) -> None:
    stdout = json.dumps({"type": "item.completed", "item": item})

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is expected_relaxed
    if expected_relaxed:
        assert audit["source_class_counts"] == {
            "model_authored_source": 1,
            "strict": 1,
        }
    else:
        assert audit["detector_counts"]["credential_assignment"] >= 1
        assert audit["source_class_counts"] == {"strict": 1}
    _assert_audit_count_conservation(audit)


def test_codex_jsonl_failed_mutation_result_and_extra_metadata_remain_strict() -> None:
    source = "token = cursor"
    strict_marker = "password=unredacted-result-value"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "status": "failed",
                "server": "webarchiver",
                "name": "write_draft_files",
                "arguments": {
                    "files": [{"path": "plans.py", "content": source}],
                    "metadata": strict_marker,
                },
                "result": {"isError": True, "message": strict_marker},
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["source_class_counts"]["model_authored_source"] == 1
    assert audit["detector_counts"]["credential_assignment"] >= 2
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    "item",
    (
        {
            "type": "mcp_tool_call",
            "server": "other",
            "name": "write_draft_files",
            "arguments": {"files": [{"path": "plans.py", "content": "token = cursor"}]},
            "result": {"status": "ok"},
        },
        {
            "type": "mcp_tool_call",
            "server": "webarchiver",
            "name": "write_draft_files",
            "tool": "fetch_live_url",
            "arguments": {"files": [{"path": "plans.py", "content": "token = cursor"}]},
            "result": {"status": "ok"},
        },
    ),
)
def test_codex_jsonl_forged_or_conflicting_mutation_identity_remains_strict(
    item: dict[str, object],
) -> None:
    audit = audit_codex_jsonl_model_visible_output(
        json.dumps({"type": "item.completed", "item": item})
    )

    assert audit["passed"] is False
    assert audit["source_class_counts"] == {"strict": 1}
    assert audit["detector_counts"]["credential_assignment"] >= 1
    _assert_audit_count_conservation(audit)


def test_codex_jsonl_reference_arguments_remain_strict() -> None:
    marker = "postgresql://user:pass@db.example.invalid/site"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "name": "read_reference_file",
                "arguments": {"path": marker},
                "result": "token: str; authorization=authorization",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False
    assert audit["detector_counts"]["database_dsn"] >= 1
    assert audit["detector_counts"]["url_userinfo"] >= 1
    assert audit["source_class_counts"] == {
        "strict": 1,
        "trusted_source": 1,
    }
    _assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    "arguments",
    (
        {"name": "read_reference_file", "arguments": {"path": "public.py"}},
        json.dumps(
            {
                "name": "read_reference_file",
                "arguments": {"path": "public.py"},
            }
        ),
    ),
)
def test_codex_jsonl_dispatcher_reference_result_uses_verified_source_scan(
    arguments: object,
) -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "tool": "call_tool",
                "arguments": arguments,
                "result": "token: str; authorization=authorization",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is True


@pytest.mark.parametrize(
    "item",
    (
        {
            "type": "mcp_tool_call",
            "tool": "call_tool",
            "arguments": {"name": "fetch_live_url", "arguments": {}},
            "result": "token=unredacted-value",
        },
        {
            "type": "mcp_tool_call",
            "tool": "fetch_live_url",
            "arguments": {"name": "read_reference_file"},
            "result": "token=unredacted-value",
        },
        {
            "type": "mcp_tool_call",
            "tool": "call_tool",
            "arguments": {},
            "result": {
                "name": "read_reference_file",
                "content": "token=unredacted-value",
            },
        },
    ),
)
def test_codex_jsonl_dispatcher_does_not_trust_unverified_provenance(
    item: dict[str, object],
) -> None:
    stdout = json.dumps({"type": "item.completed", "item": item})

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False


def test_codex_jsonl_dispatcher_reference_still_blocks_exact_secret() -> None:
    secret = "synthetic-sensitive-reference-value"
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "tool": "call_tool",
                "arguments": {"name": "read_reference_file", "arguments": {}},
                "result": secret,
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(
        stdout,
        forbidden_values={"credential_or_connection_string": (secret,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"credential_or_connection_string": 1}


def test_codex_jsonl_non_reference_result_keeps_strict_credential_scan() -> None:
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "name": "fetch_live_url",
                "result": "token=unredacted-value",
            },
        }
    )

    audit = audit_codex_jsonl_model_visible_output(stdout)

    assert audit["passed"] is False


def test_codex_jsonl_audit_checks_malformed_stream_lines() -> None:
    forbidden_path = "/root/projects/aichiver/private"

    audit = audit_codex_jsonl_model_visible_output(
        f"not-json {forbidden_path}",
        forbidden_values={"host_path": (forbidden_path,)},
    )

    assert audit["passed"] is False
    assert audit["category_counts"]["host_path"] >= 1
