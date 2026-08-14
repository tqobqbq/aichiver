from __future__ import annotations

import json

import pytest

from webarchiver.site_ai.validation_feedback_codec import (
    ValidationFeedbackError,
    base_summary,
    dumps_summary,
    fallback_summary,
    invocation_diagnostic,
    loads_summary,
    no_op_summary,
)


def test_codec_round_trips_every_canonical_variant() -> None:
    variants = (
        fallback_summary(),
        base_summary([invocation_diagnostic(stage="trial")]),
        no_op_summary(base_summary([invocation_diagnostic()])),
    )
    for value in variants:
        encoded = dumps_summary(value)
        assert loads_summary(encoded) == value
        assert len(encoded.encode("utf-8")) <= 4000


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("error_code", "database_error"),
        ("reason_code", "positional_parameter_count_mismatch"),
        (
            "database",
            {
                "origin": "ctx.db.execute",
                "error_kind": "SyntaxError",
                "sqlstate": "42601",
                "call_index": 777,
            },
        ),
    ),
)
def test_codec_rejects_candidate_controlled_invocation_provenance(
    field: str,
    value: object,
) -> None:
    summary = base_summary([invocation_diagnostic(stage="trial")])
    summary["diagnostics"][0][field] = value  # type: ignore[index]

    with pytest.raises(ValidationFeedbackError):
        loads_summary(json.dumps(summary, separators=(",", ":")))


def test_codec_round_trips_candidate_error_and_frames() -> None:
    summary = base_summary(
        [
            invocation_diagnostic(
                stage="trial",
                candidate_error=[
                    {
                        "type": "CandidateDataError",
                        "message": (
                            "candidate data error: stage=media field=status_code "
                            "expected=2xx integer observed=int"
                        ),
                    },
                    {"type": "KeyError", "message": "'body'"},
                ],
                frames=[
                    {
                        "role": "symptom",
                        "path": "lifecycle.py",
                        "line": 103,
                        "function": "_response_body",
                    }
                ],
            )
        ]
    )
    encoded = dumps_summary(summary)
    assert loads_summary(encoded) == summary


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("candidate_error", []),
        ("candidate_error", [{"type": "not an identifier!"}]),
        ("candidate_error", [{"type": "Ok", "message": ""}]),
        ("candidate_error", [{"type": "Ok", "message": "x" * 601}]),
        ("candidate_error", [{"type": "Ok", "message": "line\nbreak"}]),
        ("candidate_error", [{"type": "Ok", "extra": 1}]),
        ("candidate_error", [{"type": "Ok"}] * 4),
        ("frames", []),
        (
            "frames",
            [
                {
                    "role": "other",
                    "path": "lifecycle.py",
                    "line": 1,
                    "function": "run",
                }
            ],
        ),
        (
            "frames",
            [
                {
                    "role": "symptom",
                    "path": "../escape.py",
                    "line": 1,
                    "function": "run",
                }
            ],
        ),
        (
            "frames",
            [
                {
                    "role": "symptom",
                    "path": "/absolute.py",
                    "line": 1,
                    "function": "run",
                }
            ],
        ),
        (
            "frames",
            [
                {
                    "role": "symptom",
                    "path": "lifecycle.py",
                    "line": 0,
                    "function": "run",
                }
            ],
        ),
        (
            "frames",
            [
                {
                    "role": "symptom",
                    "path": "lifecycle.py",
                    "line": 1,
                    "function": "bad name",
                }
            ],
        ),
    ),
)
def test_codec_rejects_malformed_candidate_error_and_frames(
    field: str,
    value: object,
) -> None:
    summary = base_summary([invocation_diagnostic(stage="trial")])
    summary["diagnostics"][0][field] = value  # type: ignore[index]

    with pytest.raises(ValidationFeedbackError):
        loads_summary(json.dumps(summary, separators=(",", ":")))


def test_codec_rejects_database_specific_invocation_message() -> None:
    summary = base_summary([invocation_diagnostic(stage="trial")])
    summary["message"] = "DatabaseRpcError: database operation failed"
    summary["diagnostics"][0]["message"] = summary["message"]  # type: ignore[index]

    with pytest.raises(ValidationFeedbackError):
        loads_summary(json.dumps(summary, separators=(",", ":")))


@pytest.mark.parametrize(
    "value",
    (
        '{"status":"failed","status":"failed"}',
        (
            '{"status":"failed","error_kinds":["ValidationFailure"],'
            '"message":"candidate validation failed","diagnostics":['
            '{"kind":"ValidationFailure","kind":"ValidationFailure",'
            '"message":"candidate validation failed"}]}'
        ),
        (
            '{"status":"failed","error_kinds":["InvocationFailed"],'
            '"message":"candidate execution failed","diagnostics":['
            '{"kind":"InvocationFailed","message":"candidate execution failed",'
            '"stage":null}]}'
        ),
        (
            '{"status":"failed","error_kinds":["InvocationFailed"],'
            '"message":"candidate execution failed","diagnostics":['
            '{"kind":"InvocationFailed","message":"candidate execution failed",'
            '"error_code":null}]}'
        ),
        (
            '{"status":"failed","error_kinds":["ValidationFailure"],'
            '"message":"candidate validation failed","diagnostics":['
            '{"kind":"ValidationFailure","message":"candidate validation failed",'
            '"code":"RuntimeError"}],"previous_failure":{}}'
        ),
        '{"status":"failed","value":NaN}',
    ),
)
def test_codec_rejects_duplicate_null_conditional_recursive_and_nonfinite_values(
    value: str,
) -> None:
    with pytest.raises(ValidationFeedbackError):
        loads_summary(value)


def test_noop_rejects_nested_noop() -> None:
    nested = no_op_summary(base_summary([invocation_diagnostic()]))
    with pytest.raises(ValidationFeedbackError):
        no_op_summary(nested)


def test_utf8_limit_is_measured_in_bytes_and_never_returns_partial_json() -> None:
    encoded = dumps_summary(fallback_summary())
    byte_size = len(encoded.encode("utf-8"))
    assert loads_summary(encoded) == fallback_summary()
    with pytest.raises(ValueError):
        dumps_summary(fallback_summary(), limit=byte_size - 1)
    oversized = json.dumps(
        fallback_summary(),
        ensure_ascii=False,
        separators=(",", ":"),
    ) + ("界" * 1400)
    with pytest.raises(ValidationFeedbackError):
        loads_summary(oversized)
