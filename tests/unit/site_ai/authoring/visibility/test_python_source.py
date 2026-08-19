from __future__ import annotations

import json
import warnings

import pytest

from aichiver.site_ai.authoring.visibility.codex_rollout import (
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
)
from aichiver.site_ai.authoring.visibility.credentials import (
    redact_model_visible_credential_assignment_values,
)
from aichiver.site_ai.authoring.visibility.scan import audit_model_visible_value
from tests.unit.site_ai.authoring.visibility.rollout_support import _write_rollout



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
