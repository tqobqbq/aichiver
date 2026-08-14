from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai import tools as tool_surface
from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance
from webarchiver.site_ai.model_visibility import audit_model_visible_value
from webarchiver.site_ai.tool_draft_files import (
    DRAFT_PATCH_CARDINALITY_RECOVERY,
    DraftFileConflictError,
)


@pytest.fixture
def tool_executor(postgres_database_engine: Engine):
    session = sessionmaker(bind=postgres_database_engine, future=True)()
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
        live_fetch_provenance=LiveFetchProvenance.create(
            apex_hostname="example.test"
        ),
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        yield execute
    finally:
        session.close()


def _draft_executor(root: Path, engine: Engine):
    session = sessionmaker(bind=engine, future=True)()
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        package_path=str(root),
        candidate_knowledge_baseline={},
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    return execute, session


def _live_body_payload(
    body: str,
    *,
    final_url: str = "https://example.test/entry",
    include_primary_chunk: bool = True,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "ok",
        "transport": "http",
        "route_id": "direct",
        "http_status": 200,
        "content_type": "application/javascript",
        "final_url": final_url,
        "fetched_at": "2026-08-09T00:00:00+00:00",
        "body_bytes": len(body.encode()),
        "body_total_chars": len(body),
        "body_sha256": "a" * 64,
        "response_handle": "live:" + "b" * 24,
        "body_match_chunks": [
            {"chunk_index": 0, "chunk_offset": 19, "body_chunk": body}
        ],
        "body_match_output_chars": len(body),
    }
    if include_primary_chunk:
        payload.update(
            {
                "body_offset": 0,
                "body_chars": len(body),
                "next_body_offset": None,
                "body_head": body,
                "body_chunk": body,
            }
        )
    return payload


def test_draft_read_audits_full_tree_before_returning_safe_partial_source(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    source = (
        "import contextvars\n"
        'scope = contextvars.ContextVar("scope")\n'
        "def enter(value):\n"
        "    token = scope.set(value)\n"
        "    return token\n"
    )
    path = tmp_path / "repair.py"
    path.write_text(source, encoding="utf-8")
    offset = source.index("    token")
    execute, session = _draft_executor(tmp_path, postgres_database_engine)
    try:
        result = execute(
            "read_draft_files",
            {"files": [{"path": "repair.py", "offset": offset}]},
        )
    finally:
        session.close()

    assert result["status"] == "ok"
    assert "token = scope.set(value)" in result["items"][0]["content"]


def test_draft_read_blocks_partial_source_when_full_tree_contains_credential(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    (tmp_path / "repair.py").write_text(
        'token = "visible-value"\nSAFE = 1\n',
        encoding="utf-8",
    )
    execute, session = _draft_executor(tmp_path, postgres_database_engine)
    try:
        result = execute(
            "read_draft_files",
            {"files": [{"path": "repair.py", "offset": 24}]},
        )
    finally:
        session.close()

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"


def test_symbol_read_error_payload_does_not_expose_candidate_source(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    source_sentinel = "SYMBOL_SOURCE_SENTINEL_SHOULD_NOT_ESCAPE"
    (tmp_path / "repair.py").write_text(
        "def duplicate():\n"
        f"    return {source_sentinel!r}\n"
        "def duplicate():\n"
        "    return None\n",
        encoding="utf-8",
    )
    execute, session = _draft_executor(tmp_path, postgres_database_engine)
    try:
        result = execute(
            "read_draft_files",
            {"files": [{"path": "repair.py", "symbol": "duplicate"}]},
        )
    finally:
        session.close()

    assert result == {
        "status": "error",
        "error": "ValueError",
        "category": "validation_error",
        "message": "draft symbol is ambiguous in the file",
    }
    assert source_sentinel not in json.dumps(result, sort_keys=True)


def test_draft_patch_conflict_exposes_only_bounded_reason_and_relative_path(
    tmp_path: Path,
    postgres_database_engine: Engine,
) -> None:
    old_sentinel = "PRIVATE_OLD_SOURCE_SENTINEL"
    new_sentinel = "PRIVATE_NEW_SOURCE_SENTINEL"
    content_sentinel = "PRIVATE_CONTENT_SENTINEL"
    source = (
        f"{old_sentinel} {content_sentinel}\n" f"{old_sentinel} {content_sentinel}\n"
    )
    (tmp_path / "repair.py").write_text(source, encoding="utf-8")
    execute, session = _draft_executor(tmp_path, postgres_database_engine)
    try:
        result = execute(
            "patch_draft_files",
            {
                "files": [
                    {
                        "path": "repair.py",
                        "expected_sha256": hashlib.sha256(
                            source.encode("utf-8")
                        ).hexdigest(),
                        "replacements": [{"old": old_sentinel, "new": new_sentinel}],
                    }
                ]
            },
        )
    finally:
        session.close()

    assert result == {
        "status": "error",
        "error": "DraftFileConflictError",
        "category": "conflict",
        "message": "draft replacement must match exactly once; read context before patching",
        "reason_code": "replacement_cardinality_mismatch",
        "path": "repair.py",
        "replacement_index": 0,
        "match_count": 2,
        "recovery": DRAFT_PATCH_CARDINALITY_RECOVERY,
    }
    rendered = json.dumps(result, ensure_ascii=False)
    for secret in (
        old_sentinel,
        new_sentinel,
        content_sentinel,
        str(tmp_path),
    ):
        assert secret not in rendered
    assert "read_draft_files line or Python-symbol context" in rendered
    assert "do not retry the unchanged call" in rendered


@pytest.mark.parametrize(
    ("attribute", "invalid_value"),
    (("replacement_index", True), ("match_count", -1)),
)
def test_draft_patch_conflict_metadata_is_revalidated_before_model_output(
    attribute: str,
    invalid_value: object,
) -> None:
    failure = DraftFileConflictError(
        "fixed safe message",
        reason_code="replacement_cardinality_mismatch",
        path="module.py",
        replacement_index=0,
        match_count=2,
    )
    setattr(failure, attribute, invalid_value)

    result = tool_surface._model_safe_exception_payload(failure)

    assert result["reason_code"] == "replacement_cardinality_mismatch"
    assert result["path"] == "module.py"
    for omitted in ("replacement_index", "match_count", "recovery"):
        assert omitted not in result


def test_dispatch_scrubs_unhandled_exception_without_unbound_host_diagnostic(
    tool_executor,
    monkeypatch,
    caplog,
    capsys,
) -> None:
    raw_message = (
        "failed at /root/private/site/config.toml; "
        "target=https://alice:p@ss@example.test/items?token=hunter2; "
        "proxy http://172.27.176.1:10808; "
        "dsn=postgresql+psycopg://dbuser:dbpass@database.internal:5432/archive; "
        "WEBARCHIVER_DATABASE_URL=mysql://envuser:envpass@db.internal/archive; "
        + "x" * 500
    )
    failure = RuntimeError(raw_message)

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail)
    caplog.set_level(logging.ERROR, logger=tool_surface.__name__)

    result = tool_executor("query_apex_urls", {})

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"
    assert result["leakage_audit"]["passed"] is False
    model_payload = json.dumps(result, ensure_ascii=False)
    for secret in (
        "/root/private",
        "alice:p@ss",
        "hunter2",
        "172.27.176.1",
        "10808",
        "dbuser",
        "dbpass",
        "database.internal",
        "envuser",
        "envpass",
        "db.internal",
    ):
        assert secret not in model_payload

    assert not [item for item in caplog.records if item.name == tool_surface.__name__]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    userinfo_failure = ValueError(
        "target rejected: https://alice:p@ss@example.test/private"
    )

    def fail_userinfo(*_args, **_kwargs):
        raise userinfo_failure

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail_userinfo)
    userinfo_result = tool_executor("query_apex_urls", {})
    assert userinfo_result["error"] == "model_visible_leakage_blocked"
    assert "alice:p@ss" not in json.dumps(userinfo_result)
    assert not [item for item in caplog.records if item.name == tool_surface.__name__]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_dispatch_exception_is_silent_with_real_logging_last_resort(
    tool_executor,
    monkeypatch,
    capsys,
) -> None:
    raw_marker = "PRIVATE_LAST_RESORT_TRACEBACK_SENTINEL"

    def fail(*_args, **_kwargs):
        raise RuntimeError(f"{raw_marker} at /root/private/tool.py")

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail)
    root_logger = logging.getLogger()
    module_logger = logging.getLogger(tool_surface.__name__)
    monkeypatch.setattr(root_logger, "handlers", [])
    monkeypatch.setattr(module_logger, "handlers", [])
    monkeypatch.setattr(module_logger, "propagate", True)
    fallback = logging.StreamHandler()
    fallback.setLevel(logging.ERROR)
    monkeypatch.setattr(logging, "lastResort", fallback)

    result = tool_executor("query_apex_urls", {})

    assert result["status"] == "error"
    assert "/root/private/tool.py" not in json.dumps(result, ensure_ascii=False)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert raw_marker not in captured.out + captured.err


def test_draft_file_conflict_is_model_recoverable_and_terminal_silent(
    tmp_path: Path,
    postgres_database_engine: Engine,
    caplog,
    capsys,
) -> None:
    existing = "existing source\n"
    (tmp_path / "router.py").write_text(existing, encoding="utf-8")
    execute, session = _draft_executor(tmp_path, postgres_database_engine)
    caplog.set_level(logging.ERROR, logger=tool_surface.__name__)
    try:
        result = execute(
            "write_draft_files",
            {
                "files": [
                    {
                        "path": "router.py",
                        "content": "replacement source\n",
                    }
                ]
            },
        )
    finally:
        session.close()

    assert result["status"] == "error"
    assert result["error"] == "DraftFileConflictError"
    assert result["category"] == "conflict"
    assert "router.py" in result["message"]
    assert "existing source" not in json.dumps(result, ensure_ascii=False)
    assert "replacement source" not in json.dumps(result, ensure_ascii=False)
    assert not [item for item in caplog.records if item.name == tool_surface.__name__]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


@pytest.mark.parametrize(
    "target_url",
    (
        "https://www.example.test/tags/マリア様がみてる/novels",
        (
            "https://www.example.test/tags/"
            "%E3%83%9E%E3%83%AA%E3%82%A2%E6%A7%98%E3%81%8C%E3%81%BF%E3%81%A6%E3%82%8B/novels"
        ),
    ),
)
def test_dispatch_preserves_complete_http_url_while_scrubbing_host_path(
    tool_executor,
    monkeypatch,
    target_url,
) -> None:
    private_path = "/root/projects/aichiver/private/runtime.json"

    def fail(*_args, **_kwargs):
        raise ValueError(f"live check {target_url}: failed at {private_path}")

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail)

    result = tool_executor("query_apex_urls", {})

    assert target_url in result["message"]
    assert "[absolute-path-redacted]" in result["message"]
    assert private_path not in result["message"]


def test_dispatch_preserves_target_url_beside_redacted_proxy(
    tool_executor,
    monkeypatch,
) -> None:
    target_url = "https://www.example.test/tags/マリア様がみてる/novels"
    proxy_url = "http://172.27.176.1:10808"

    def fail(*_args, **_kwargs):
        raise RuntimeError(f"target={target_url}; proxy {proxy_url} failed")

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail)

    result = tool_executor("query_apex_urls", {})

    assert target_url in result["message"]
    assert "[proxy-endpoint-redacted]" in result["message"]
    assert "172.27.176.1" not in result["message"]
    assert "10808" not in result["message"]


def test_dispatch_preserves_url_path_but_redacts_query_secret(
    tool_executor,
    monkeypatch,
) -> None:
    def fail(*_args, **_kwargs):
        raise ValueError(
            "target=https://example.test/作品/1?token=private-value&lang=ja"
        )

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail)

    result = tool_executor("query_apex_urls", {})

    assert "https://example.test/作品/1?token=[redacted]&lang=ja" in result["message"]
    assert "private-value" not in result["message"]


@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (ValueError("capture_ids must contain integers"), "validation_error"),
        (PermissionError("draft is read-only"), "permission_denied"),
        (TimeoutError("operation timed out"), "timeout"),
    ],
)
def test_dispatch_exposes_stable_actionable_exception_category(
    tool_executor,
    monkeypatch,
    failure,
    category,
) -> None:
    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail)

    result = tool_executor("query_apex_urls", {})

    assert result == {
        "status": "error",
        "error": type(failure).__name__,
        "category": category,
        "message": str(failure),
    }


def test_dispatch_scrubs_nested_error_payload_without_touching_success_content(
    tool_executor,
    monkeypatch,
) -> None:
    private_error = (
        "read '/srv/aichiver/private draft/0.py' through proxy.internal:3128 "
        "with redis://cache-user:cache-pass@cache.internal:6379/0"
    )

    monkeypatch.setattr(
        tool_surface,
        "_query_apex_urls",
        lambda *_args, **_kwargs: {
            "status": "invalid_codec",
            "error": {
                "type": "RuntimeError",
                "message": private_error,
                "issues": [private_error],
            },
        },
    )
    failed = tool_executor("query_apex_urls", {})

    encoded_error = repr(failed["error"])
    assert "/srv/aichiver" not in encoded_error
    assert "proxy.internal" not in encoded_error
    assert "3128" not in encoded_error
    assert "cache-user" not in encoded_error
    assert "cache-pass" not in encoded_error
    assert "[absolute-path-redacted]" in encoded_error
    assert "[network-endpoint-redacted]" in encoded_error
    assert "[database-connection-redacted]" in encoded_error

    public_text = "example body mentions /articles/1 and example.test:443"
    monkeypatch.setattr(
        tool_surface,
        "_query_apex_urls",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "message": public_text,
            "text": public_text,
        },
    )

    succeeded = tool_executor("query_apex_urls", {})
    assert succeeded["message"] == public_text
    assert succeeded["text"] == public_text


def test_live_fetch_model_copy_redacts_minified_assignment_false_positives(
    tool_executor,
    monkeypatch,
) -> None:
    body = "before-route;secret=e;middle-route;" "secret=client.current();after-route"
    raw_payload = _live_body_payload(body)
    original = json.loads(json.dumps(raw_payload))
    monkeypatch.setattr(
        tool_surface,
        "fetch_live_url",
        lambda *_args, **_kwargs: raw_payload,
    )

    result = tool_executor("fetch_live_url", {"url": "https://example.test/app.js"})

    assert result["status"] == "ok"
    assert result["body_head"] == (
        "before-route;secret=[redacted];middle-route;" "secret=[redacted];after-route"
    )
    assert result["body_chunk"] == result["body_head"]
    assert result["body_match_chunks"][0]["body_chunk"] == result["body_head"]
    assert result["body_model_redaction"] == {
        "assignment_values": 6,
        "suppressed_leaves": 0,
    }
    assert result["body_sha256"] == raw_payload["body_sha256"]
    assert result["body_offset"] == raw_payload["body_offset"]
    assert result["body_match_chunks"][0]["chunk_offset"] == 19
    assert audit_model_visible_value(result)["passed"] is True
    assert raw_payload == original


def test_live_fetch_binary_capture_crosses_model_visibility_as_metadata_only(
    tool_executor,
    monkeypatch,
) -> None:
    secret = b"sk-" + b"A" * 24
    captured = b"\x89PNG\r\n\x1a\n\xff" + secret + b" http://secret.invalid:9"
    capture = SimpleNamespace(
        html=None,
        text_content=None,
        raw_bytes=captured,
        content_type="image/png",
        status_code=200,
        final_url="https://example.test/image.png",
    )
    throttle = SimpleNamespace(
        reserve=lambda *_args, **_kwargs: SimpleNamespace(
            allowed=True,
            retry_after_seconds=0.0,
            cost=1,
        )
    )
    monkeypatch.setattr(tool_live_fetch, "require_public_http_url", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: throttle)
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda *_args, **_kwargs: capture,
    )

    result = tool_executor(
        "fetch_live_url",
        {
            "url": "https://example.test/image.png",
            "route_id": "direct",
            "body_query": "secret",
        },
    )

    assert result["status"] == "ok"
    assert result["http_status"] == 200
    assert result["content_type"] == "image/png"
    assert result["final_url"] == "https://example.test/image.png"
    assert result["body_bytes"] == len(captured)
    assert result["body_sha256"] == hashlib.sha256(captured).hexdigest()
    assert result["body_sha256_basis"] == "capture_raw_bytes"
    assert result["body_observation"] == "bytes_only"
    assert result["body_text_available"] is False
    assert result["body_query_unavailable"] == "body_text_unavailable"
    for key in (
        "response_handle",
        "body_head",
        "body_chunk",
        "body_total_chars",
        "body_query_results",
        "body_match_chunks",
    ):
        assert key not in result
    assert secret.decode() not in repr(result)
    assert "secret.invalid" not in repr(result)
    assert audit_model_visible_value(result)["passed"] is True


@pytest.mark.parametrize(
    ("body", "private_value"),
    (
        (
            "Authorization: Bearer opaqueBearerValue0123456789",
            "opaqueBearerValue0123456789",
        ),
        (
            "authorization=Basic YWxpY2U6c3ludGhldGlj=",
            "YWxpY2U6c3ludGhldGlj=",
        ),
    ),
)
def test_live_fetch_redacts_complete_authorization_value(
    tool_executor,
    monkeypatch,
    body: str,
    private_value: str,
) -> None:
    raw_payload = _live_body_payload(body)
    monkeypatch.setattr(
        tool_surface,
        "fetch_live_url",
        lambda *_args, **_kwargs: raw_payload,
    )

    result = tool_executor("fetch_live_url", {"url": "https://example.test/app.js"})

    assert result["status"] == "ok"
    assert private_value not in repr(result)
    assert result["body_model_redaction"] == {
        "assignment_values": 3,
        "suppressed_leaves": 0,
    }
    assert audit_model_visible_value(result)["passed"] is True
    assert raw_payload["body_head"] == body


@pytest.mark.parametrize(
    ("body", "private_tail"),
    (
        ('token=build("opaqueCredentialTail")', "opaqueCredentialTail"),
        (
            r'{"token":"prefix\"remainingSyntheticValue"}',
            "remainingSyntheticValue",
        ),
        (
            '{"token":"prefix\'remainingSyntheticValue"}',
            "remainingSyntheticValue",
        ),
        ('token="[redacted]"opaqueTail', "opaqueTail"),
        ('token=[redacted]"quoteEnvelopeTail"', "quoteEnvelopeTail"),
        ('token=guardValue&&"secondOpaqueCredential"', "secondOpaqueCredential"),
        ("token=guardValue}opaqueTail", "opaqueTail"),
        ("token=guardValue]opaqueTail", "opaqueTail"),
        (
            'token=client\n.current("crossLineOpaqueCredential")',
            "crossLineOpaqueCredential",
        ),
        ('token="unterminatedSyntheticCredential', "unterminatedSyntheticCredential"),
        ("token='unterminatedSyntheticCredential", "unterminatedSyntheticCredential"),
        (r"token=\escapedSyntheticCredential", "escapedSyntheticCredential"),
        ("token=\ncrossLineSyntheticCredential", "crossLineSyntheticCredential"),
        ("token\\\n=crossLineSyntheticCredential", "crossLineSyntheticCredential"),
        (
            "obj.token\\\n=crossLineSyntheticCredential",
            "crossLineSyntheticCredential",
        ),
        (
            "Authorization: Bearer firstOpaqueValue secondOpaqueValue",
            "secondOpaqueValue",
        ),
        (
            "Authorization: Bearer firstOpaqueValue\nsecondOpaqueValue",
            "secondOpaqueValue",
        ),
        (
            "Authorization:\nBearer crossLineOpaqueValue",
            "crossLineOpaqueValue",
        ),
        (
            "Authorization\\\n: Bearer crossLineOpaqueValue",
            "crossLineOpaqueValue",
        ),
    ),
)
def test_live_fetch_suppresses_ambiguous_credential_rhs_without_tail_leakage(
    tool_executor,
    monkeypatch,
    body: str,
    private_tail: str,
) -> None:
    raw_payload = _live_body_payload(body)
    monkeypatch.setattr(
        tool_surface,
        "fetch_live_url",
        lambda *_args, **_kwargs: raw_payload,
    )

    result = tool_executor("fetch_live_url", {"url": "https://example.test/app.js"})

    assert result["status"] == "ok"
    assert private_tail not in repr(result)
    assert result["body_head"] == "[live-body-context-redacted]"
    assert result["body_chunk"] == "[live-body-context-redacted]"
    assert result["body_match_chunks"][0]["body_chunk"] == (
        "[live-body-context-redacted]"
    )
    assert result["body_model_redaction"] == {
        "assignment_values": 0,
        "suppressed_leaves": 3,
    }
    assert audit_model_visible_value(result)["passed"] is True
    assert raw_payload["body_head"] == body


def test_live_fetch_redacts_real_assignment_on_initial_and_continuation_outputs(
    tool_executor,
    monkeypatch,
) -> None:
    private_value = "synthetic-private-value"
    raw_body = f'before;token="{private_value}";after'
    raw_cache = {"live:" + "b" * 24: raw_body}
    calls: list[dict[str, object]] = []

    def fetch(_context, arguments):
        calls.append(dict(arguments))
        if "response_handle" in arguments:
            assert raw_cache[arguments["response_handle"]] == raw_body
            return _live_body_payload(raw_body, include_primary_chunk=False)
        return _live_body_payload(raw_body)

    monkeypatch.setattr(tool_surface, "fetch_live_url", fetch)

    initial = tool_executor(
        "fetch_live_url",
        {"url": "https://example.test/app.js", "route_id": "direct"},
    )
    continued = tool_executor(
        "fetch_live_url",
        {"response_handle": initial["response_handle"], "body_query": "before"},
    )

    assert private_value not in repr(initial)
    assert private_value not in repr(continued)
    assert initial["body_head"] == 'before;token="[redacted]";after'
    assert continued["body_match_chunks"][0]["body_chunk"] == (
        'before;token="[redacted]";after'
    )
    assert initial["body_sha256"] == "a" * 64
    assert initial["body_offset"] == 0
    assert continued["body_match_chunks"][0]["chunk_offset"] == 19
    assert raw_cache == {"live:" + "b" * 24: raw_body}
    assert len(calls) == 2
    assert audit_model_visible_value(initial)["passed"] is True
    assert audit_model_visible_value(continued)["passed"] is True


def test_live_fetch_suppresses_body_leaf_with_standalone_secret_signature(
    tool_executor,
    monkeypatch,
) -> None:
    secret_signature = "sk-" + "A" * 24
    raw_body = f"before {secret_signature} after"
    raw_payload = _live_body_payload(raw_body)
    monkeypatch.setattr(
        tool_surface,
        "fetch_live_url",
        lambda *_args, **_kwargs: raw_payload,
    )

    result = tool_executor("fetch_live_url", {"url": "https://example.test/app.js"})

    assert result["status"] == "ok"
    assert secret_signature not in repr(result)
    assert result["body_head"] == "[live-body-context-redacted]"
    assert result["body_chunk"] == "[live-body-context-redacted]"
    assert result["body_match_chunks"][0]["body_chunk"] == (
        "[live-body-context-redacted]"
    )
    assert result["body_model_redaction"] == {
        "assignment_values": 0,
        "suppressed_leaves": 3,
    }
    assert raw_payload["body_head"] == raw_body
    assert audit_model_visible_value(result)["passed"] is True


def test_live_fetch_final_url_still_hard_blocks_userinfo(
    tool_executor,
    monkeypatch,
) -> None:
    userinfo = "synthetic-user:synthetic-pass"
    raw_payload = _live_body_payload(
        "safe public body",
        final_url=f"https://{userinfo}@example.test/entry",
    )
    monkeypatch.setattr(
        tool_surface,
        "fetch_live_url",
        lambda *_args, **_kwargs: raw_payload,
    )

    result = tool_executor("fetch_live_url", {"url": "https://example.test/entry"})

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"
    assert userinfo not in repr(result)


def test_non_fetch_tool_body_named_field_still_hard_blocks_assignment(
    tool_executor,
    monkeypatch,
) -> None:
    raw_body = "before;secret=e;after"
    monkeypatch.setattr(
        tool_surface,
        "_query_apex_urls",
        lambda *_args, **_kwargs: {"status": "ok", "body_chunk": raw_body},
    )

    result = tool_executor("query_apex_urls", {})

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"
    assert raw_body not in repr(result)


@pytest.mark.parametrize(
    "leaked_value",
    (
        "http://proxy-user:proxy-pass@172.27.176.1:10808",
        "172.27.176.1",
        "proxy-pass",
    ),
)
def test_dispatch_blocks_exact_proxy_endpoint_fragments(
    monkeypatch,
    leaked_value,
    postgres_database_engine: Engine,
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    session = sessionmaker(bind=postgres_database_engine, future=True)()
    session.add(
        ProxyEndpoint(
            proxy_url="http://proxy-user:proxy-pass@172.27.176.1:10808",
            label="private-route",
            enabled=True,
            health="unknown",
        )
    )
    session.flush()
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_surface,
        "_invoke_site_ai_tool",
        lambda *_args, **_kwargs: {"status": "ok", "value": leaked_value},
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        result = execute("query_apex_urls", {})
    finally:
        session.close()

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"
    assert result["leakage_audit"]["category_counts"]["proxy_endpoint"] >= 1
    assert leaked_value not in repr(result)


@pytest.mark.parametrize(
    "payload",
    (
        {"status": "ok", "proxy_port": 10808},
        {"status": "ok", "proxy": {"username": "proxy-user"}},
    ),
)
def test_dispatch_blocks_ambiguous_proxy_fragments_in_proxy_context(
    monkeypatch,
    payload,
    postgres_database_engine: Engine,
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    session = sessionmaker(bind=postgres_database_engine, future=True)()
    session.add(
        ProxyEndpoint(
            proxy_url="http://proxy-user:proxy-pass@172.27.176.1:10808",
            label="private-route",
            enabled=True,
            health="unknown",
        )
    )
    session.flush()
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_surface,
        "_invoke_site_ai_tool",
        lambda *_args, **_kwargs: payload,
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        result = execute("query_apex_urls", {})
    finally:
        session.close()

    assert result["error"] == "model_visible_leakage_blocked"
    assert "10808" not in repr(result)
    assert "proxy-user" not in repr(result)


def test_dispatch_allows_proxy_fragment_collisions_in_normal_content(
    monkeypatch,
    postgres_database_engine: Engine,
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    session = sessionmaker(bind=postgres_database_engine, future=True)()
    session.add(
        ProxyEndpoint(
            proxy_url="http://proxy-user@172.27.176.1:10808",
            label="private-route",
            enabled=True,
            health="unknown",
        )
    )
    session.flush()
    public_payload = {
        "status": "ok",
        "record_count": 10808,
        "author": "proxy-user",
    }
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_surface,
        "_invoke_site_ai_tool",
        lambda *_args, **_kwargs: public_payload,
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        assert execute("query_apex_urls", {}) == public_payload
    finally:
        session.close()


def test_proxy_fragment_scan_continues_after_malformed_endpoint(
    monkeypatch,
    postgres_database_engine: Engine,
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    session = sessionmaker(bind=postgres_database_engine, future=True)()
    session.add_all(
        [
            ProxyEndpoint(
                proxy_url="http://malformed.test:99999",
                label="malformed",
                enabled=True,
                health="unknown",
            ),
            ProxyEndpoint(
                proxy_url="http://172.27.176.1:10808",
                label="private-route",
                enabled=True,
                health="unknown",
            ),
        ]
    )
    session.flush()
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_surface,
        "_invoke_site_ai_tool",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "value": "172.27.176.1",
        },
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        result = execute("query_apex_urls", {})
    finally:
        session.close()

    assert result["error"] == "model_visible_leakage_blocked"
    assert "172.27.176.1" not in repr(result)


def test_proxy_inventory_failure_blocks_the_model_tool_boundary(
    monkeypatch,
    postgres_database_engine: Engine,
) -> None:
    session = sessionmaker(bind=postgres_database_engine, future=True)()
    monkeypatch.setattr(
        session,
        "query",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("synthetic proxy inventory failure")
        ),
    )
    context = tool_surface.SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        result = execute("query_apex_urls", {})
    finally:
        session.close()

    assert result == {
        "status": "error",
        "error": "model_visibility_scan_unavailable",
    }
