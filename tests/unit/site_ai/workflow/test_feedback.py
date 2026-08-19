from __future__ import annotations

import inspect
import json

import pytest

from aichiver.site_ai.workflow import feedback as feedback_codec
from aichiver.site_ai.workflow.feedback import (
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
        base_summary([invocation_diagnostic(stage="trusted_worker")]),
        no_op_summary(base_summary([invocation_diagnostic()])),
    )
    for value in variants:
        encoded = dumps_summary(value)
        assert loads_summary(encoded) == value
        assert len(encoded.encode("utf-8")) <= 4000


@pytest.mark.parametrize("stage", ("run", "sandbox", "broker", "", 1, True))
def test_codec_rejects_retired_or_malformed_invocation_stages(stage: object) -> None:
    with pytest.raises(ValidationFeedbackError, match="stage"):
        invocation_diagnostic(stage=stage)  # type: ignore[arg-type]


def test_codec_rejects_retired_helper_and_plan_evidence_shapes() -> None:
    summary = base_summary([invocation_diagnostic(stage="trusted_worker")])
    summary["diagnostics"][0]["helper"] = {  # type: ignore[index]
        "method": "http.get",
        "outcome": "ok",
    }
    with pytest.raises(ValidationFeedbackError):
        loads_summary(json.dumps(summary, separators=(",", ":")))

    with pytest.raises(ValidationFeedbackError, match="code"):
        feedback_codec.validation_diagnostic_code("ValidationPlanEvidenceMissing")


def test_codec_exports_no_broker_helper_observation_surface() -> None:
    source = inspect.getsource(feedback_codec)
    for retired in (
        "helper_observation",
        "HELPER_METHODS",
        "HELPER_OUTCOMES",
        "ensure_" + "crawl_plan",
    ):
        assert retired not in source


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
