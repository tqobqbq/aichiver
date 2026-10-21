from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.artifact_identity import pack_artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture_identity import pack_capture_id
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from scripts import site_ai_authoring_evidence_tool as tool


def _row(**overrides: object) -> SimpleNamespace:
    values = {
        "id": pack_capture_id(31 * 24 * 60 * 60, 0, 1),
        "http_status": 201,
        "final_url_override": "https://example.test/final",
        "is_https": True,
        "path": "/start",
        "subdomain": None,
        "apex_hostname": "example.test",
        "artifact_id": pack_artifact_id(0, 11),
        "content_key": pack_artifact_content_key(size_bytes=23, content_hash=b"x" * 16),
        "content_type": "application/json",
    }
    return SimpleNamespace(**{**values, **overrides})


def test_row_payload_exposes_the_artifact_range_without_body() -> None:
    payload = tool._row_payload(_row(), kind="get")

    assert payload == {
        "capture": {
            "kind": "get",
            "id": pack_capture_id(31 * 24 * 60 * 60, 0, 1),
            "captured_at_utc": "2026-09-01T00:00:00Z",
            "http_status": 201,
            "content_type": "application/json",
        },
        "url": "https://example.test/start",
        "final_url": "https://example.test/final",
        "artifact": {"file": "00000000000000000000.pack", "offset": 11, "size": 23},
    }


def test_row_payload_defaults_status_and_omits_absent_final_url() -> None:
    payload = tool._row_payload(_row(http_status=None, final_url_override=None, subdomain="www"), kind="post")

    assert payload["capture"]["http_status"] == 200  # type: ignore[index]
    assert payload["url"] == "https://www.example.test/start"
    assert "final_url" not in payload


@pytest.mark.parametrize("value", [SIGNED_INT32_MIN, -5, 0, SIGNED_INT32_MAX])
def test_apex_domain_id_argument_accepts_signed_int32(value: int) -> None:
    args = tool._parser().parse_args(["captures", "--apex-domain-id", str(value)])

    assert (args.apex_domain_id, args.kind, args.limit) == (value, "all", 8)


@pytest.mark.parametrize(
    "arguments",
    [
        [f"--apex-domain-id={SIGNED_INT32_MIN - 1}"],
        [f"--apex-domain-id={SIGNED_INT32_MAX + 1}"],
        ["--apex-domain-id=1.0"],
        ["--apex-domain-id=1", "--limit=0"],
        ["--apex-domain-id=1", "--limit=33"],
    ],
)
def test_arguments_reject_values_outside_their_bounds(arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        tool._parser().parse_args(["captures", *arguments])


def test_missing_database_url_is_a_json_error(monkeypatch, capsys) -> None:
    monkeypatch.delenv("AICHIVER_DATABASE_URL", raising=False)

    assert tool.main(["captures", "--apex-domain-id", str(SIGNED_INT32_MIN)]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "error",
        "error_type": "EvidenceToolError",
        "message": "AICHIVER_DATABASE_URL is required",
    }


@pytest.mark.parametrize("output", ["-", "/dev/stdout"])
def test_stdout_export_errors_do_not_pollute_body_stream(monkeypatch, capsys, output: str) -> None:
    monkeypatch.delenv("AICHIVER_DATABASE_URL", raising=False)

    assert tool.main(["export", "--kind", "get", "--capture-id", "1", "--output", output]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error_type"] == "EvidenceToolError"


def test_help_does_not_require_full_application_settings() -> None:
    completed = subprocess.run(
        [sys.executable, str(Path(tool.__file__).resolve()), "--help"],
        check=False,
        text=True,
        capture_output=True,
        env={"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=30,
    )

    assert completed.returncode == 0
    assert "capture and artifact-range evidence" in completed.stdout
