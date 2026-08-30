from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.feedback_redaction import (
    redact_model_visible_credential_assignment_values,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("password=secret", "password=[redacted]"),
        ('"token":"secret"', '"token":"[redacted]"'),
        ("client.api_key='secret'", "client.api_key='[redacted]'"),
        (
            "authorization: Bearer abc.def-123",
            "authorization: [redacted]",
        ),
    ),
)
def test_complete_credential_assignments_are_redacted(
    value: str,
    expected: str,
) -> None:
    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        value
    )

    assert redacted == expected
    assert count == 1
    assert ambiguous is False


@pytest.mark.parametrize(
    "value",
    (
        "password=[redacted]",
        "password=<redacted>",
        'password="[redacted]"',
        "password='<redacted>'",
        "password=null",
    ),
)
def test_already_safe_values_are_stable(value: str) -> None:
    assert redact_model_visible_credential_assignment_values(value) == (
        value,
        0,
        False,
    )


@pytest.mark.parametrize(
    "value",
    (
        "password=secret, host=db",
        "password=",
        'password="unterminated',
        "token=secret & next=value",
    ),
)
def test_uncertain_credential_rhs_is_flagged_without_partial_rewrite(
    value: str,
) -> None:
    redacted, count, ambiguous = redact_model_visible_credential_assignment_values(
        value
    )

    assert redacted == value
    assert count == 0
    assert ambiguous is True


def test_redactor_requires_exact_text() -> None:
    with pytest.raises(TypeError, match="must be text"):
        redact_model_visible_credential_assignment_values(7)  # type: ignore[arg-type]
