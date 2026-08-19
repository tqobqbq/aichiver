from __future__ import annotations

import pytest

from tests.unit.site_ai.authoring.visibility.audit_contract import (
    assert_audit_count_conservation,
)

from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_model_authored_source_tree,
    audit_model_visible_model_authored_source_value,
    audit_model_visible_source_value,
    audit_model_visible_value,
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
        'marker = "aichiver-site-ai-runtime"\n'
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
    assert_audit_count_conservation(authored)
    assert_audit_count_conservation(strict)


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
            ".aichiver-site-ai-runtime/private-run",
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
    assert_audit_count_conservation(audit)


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
    assert_audit_count_conservation(blocked)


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
    assert_audit_count_conservation(audit)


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
    assert_audit_count_conservation(audit)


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
    assert_audit_count_conservation(audit)


def test_allowed_code_owned_host_path_still_exempts_path_only() -> None:
    workspace = "/workspace/site-ai-current"

    audit = audit_model_visible_value(
        {"cwd": workspace, "draft": f"{workspace}/drafts/current"},
        allowed_literals=(workspace,),
        forbidden_values={"host_path": (workspace,)},
    )

    assert audit["passed"] is True
    assert audit["category_counts"] == {}
    assert_audit_count_conservation(audit)


@pytest.mark.parametrize(
    ("text", "allowed", "expected_detector"),
    (
        (
            "/root/.codex/private/session.jsonl",
            ".codex",
            "host_path",
        ),
        (
            ".aichiver-site-ai-runtime/private-run",
            "aichiver-site-ai-runtime",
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
    assert_audit_count_conservation(audit)
