from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
    redact_model_visible_credential_assignment_values,
)
from aichiver.site_ai.authoring.visibility.scan import audit_model_visible_value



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


def test_proxy_pool_boolean_control_is_not_treated_as_an_endpoint() -> None:
    forbidden = model_boundary_forbidden_values(
        {"AICHIVER_PROXY_POOL_ENABLED": "true"}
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
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS": ("12000000"),
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS": (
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
