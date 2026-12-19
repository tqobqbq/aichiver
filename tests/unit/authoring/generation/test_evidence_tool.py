from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from aichiver.artifact_identity import pack_artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.archive.replay.capture_lookup import ReplaySelection
from aichiver.capture_identity import pack_capture_id
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import Artifact, GetCapture, GetUrl, PostCapture, PostUrl
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from scripts import site_ai_authoring_evidence_tool as tool


def _selection(*, kind="get", body_size=23, **capture_values) -> ReplaySelection:
    capture_model, url_model = (GetCapture, GetUrl) if kind == "get" else (PostCapture, PostUrl)
    capture = capture_model(**{
        "id": pack_capture_id(31 * 24 * 60 * 60, 0, 1),
        "http_status": 201, "final_url_override": "https://example.test/final",
        "error_kind": None, "error_message": None, **capture_values,
    })
    return ReplaySelection(
        kind=kind, capture=capture, url=url_model(),
        artifact=None if body_size is None else Artifact(
            id=pack_artifact_id(0, 11),
            content_key=pack_artifact_content_key(size_bytes=body_size, content_hash=b"x" * 16),
        ),
        original_url="https://example.test/start", capture_second=0,
        response_content_type="application/json",
        request_artifact=None if kind == "get" else Artifact(id=27),
        request_content_type=None if kind == "get" else "text/plain",
    )


def test_selection_exposes_request_and_artifact_identity_without_packfile_layout() -> None:
    payload = tool._selection_payload(_selection())

    assert payload == {
        "capture": {
            "kind": "get",
            "id": pack_capture_id(31 * 24 * 60 * 60, 0, 1),
            "captured_at_utc": "2026-09-01T00:00:00Z",
            "http_status": 201,
            "content_type": "application/json",
            "error_kind": None,
            "error_message": None,
            "body_available": True,
        },
        "url": "https://example.test/start",
        "final_url": "https://example.test/final",
        "request": {"method": "GET", "content_type": None, "body_artifact_id": None},
        "artifact": {"id": pack_artifact_id(0, 11), "size": 23},
    }


def test_unknown_status_stays_unknown_and_post_request_body_identity_is_exposed() -> None:
    payload = tool._selection_payload(_selection(kind="post", http_status=None, final_url_override=None))

    assert payload["capture"]["http_status"] is None
    assert payload["request"] == {"method": "POST", "content_type": "text/plain", "body_artifact_id": 27}
    assert "final_url" not in payload


def test_capture_listing_paginates_and_shortens_only_optional_fields(monkeypatch, capsys):
    from contextlib import nullcontext

    def previous(db, *, capture_kind, apex_domain_id, max_capture_id, limit):
        assert (capture_kind, apex_domain_id, max_capture_id, limit) == ("get", 9, 122, 8)
        return [122, 121]

    rows = [_selection(id=122), _selection(id=121, error_kind=GetUrlErrorKind.NETWORK_ERROR,
                                          error_message="x" * 300, body_size=None)]
    monkeypatch.setenv("AICHIVER_DATABASE_URL", "sqlite://")
    monkeypatch.setattr(tool, "_session", lambda _: nullcontext())
    monkeypatch.setattr(tool.capture_lookup, "domain_capture_ids", previous)
    monkeypatch.setattr(tool.capture_lookup, "capture_selections", lambda db, **_: rows)
    args = ["captures", "--apex-domain-id", "9", "--kind", "get", "--before-id", "123"]
    assert tool.main(args) == 0
    latest, failed = json.loads(capsys.readouterr().out)["captures"]
    assert "request" not in latest and "error_message" not in latest["capture"]
    assert failed["capture"]["error_message"] == "x" * 200 + "…"
    assert tool.main([*args, "--detail"]) == 0
    assert json.loads(capsys.readouterr().out)["captures"] == [tool._selection_payload(row) for row in rows]
    assert tool._selection_payload(_selection(kind="post"), detail=False)["request"]["body_artifact_id"] == 27


@pytest.mark.parametrize("body_size", [None, 0, 23])
def test_failed_capture_preserves_error_and_distinguishes_absent_and_empty_body(body_size) -> None:
    payload = tool._selection_payload(_selection(
        body_size=body_size, error_kind=GetUrlErrorKind.NETWORK_ERROR, error_message="response interrupted",
    ))

    assert payload["capture"]["error_kind"] == "network_error"
    assert payload["capture"]["error_message"] == "response interrupted"
    assert payload["capture"]["body_available"] is (body_size is not None)
    assert payload["artifact"] == (None if body_size is None else {"id": 11, "size": body_size})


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
        ["--apex-domain-id=1", "--before-id=-1"],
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


@pytest.mark.parametrize("command", ["captures", "apexes", "export"])
@pytest.mark.parametrize("fail", [False, True])
def test_commands_close_sessions_and_dispose_engines_on_success_and_failure(
    monkeypatch, tmp_path, capsys, command, fail,
) -> None:
    from unittest.mock import Mock

    from sqlalchemy import create_engine, event, text
    from sqlalchemy.pool import NullPool

    engine = create_engine("sqlite://", poolclass=NullPool)
    closed = []
    event.listen(engine, "close", lambda *_: closed.append(True))
    dispose = Mock(wraps=engine.dispose)
    monkeypatch.setattr(engine, "dispose", dispose)
    factory = Mock(return_value=engine)
    monkeypatch.setattr(tool, "create_engine", factory)
    monkeypatch.setenv("AICHIVER_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("AICHIVER_ARTIFACT_PACKFILE_ROOT", str(tmp_path / "packfiles"))

    def query(db, **kwargs):
        assert db.scalar(text("SELECT 1")) == 1
        if fail and command != "export":
            raise RuntimeError("query failed")
        return [] if command == "captures" else {"items": []} if command == "apexes" else _selection()

    monkeypatch.setattr(tool.capture_lookup, "domain_capture_ids", query)
    monkeypatch.setattr(tool.capture_lookup, "capture_selections", lambda *args, **kwargs: [])
    monkeypatch.setattr(tool, "search_apexes", query)
    monkeypatch.setattr(tool.capture_lookup, "capture_selection", query)
    monkeypatch.setattr(tool.capture_lookup, "read_selection_bytes", lambda *args, **kwargs: b"body")
    output = tmp_path / "missing" / "body" if fail else tmp_path / "body"
    arguments = {
        "captures": ["captures", "--apex-domain-id", "1", "--kind", "get"],
        "apexes": ["apexes", "--query", "example"],
        "export": ["export", "--kind", "get", "--capture-id", "1", "--output", str(output)],
    }[command]
    assert tool.main(arguments) == int(fail)
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == ("error" if fail else "ok")
    assert closed == [True]
    factory.assert_called_once_with("sqlite://", poolclass=NullPool)
    dispose.assert_called_once_with()
    if command == "export" and not fail:
        assert output.read_bytes() == b"body"


def test_session_initialization_failure_still_disposes_engine(monkeypatch) -> None:
    from unittest.mock import Mock

    engine = Mock()
    monkeypatch.setattr(tool, "create_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(tool, "Session", Mock(side_effect=RuntimeError("session unavailable")))
    with pytest.raises(RuntimeError, match="session unavailable"):
        with tool._session("sqlite://"):
            pytest.fail("session creation failed")
    engine.dispose.assert_called_once_with()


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
    assert "capture and request/response evidence" in completed.stdout
