from __future__ import annotations

import hashlib

import json

import logging

from pathlib import Path

from types import SimpleNamespace

import pytest

from sqlalchemy import Engine

from sqlalchemy.orm import sessionmaker

from aichiver.site_ai.authoring.tools import facade as tool_facade

from aichiver.site_ai.authoring.tools import dispatch as tool_dispatch

from aichiver.site_ai.authoring.tools import queries_apex as tool_queries_apex

from aichiver.site_ai.authoring.tools.context import SiteAiToolContext

from aichiver.site_ai.authoring.tools import live_fetch as tool_live_fetch

from aichiver.site_ai.authoring.tools.live_fetch_provenance import LiveFetchProvenance

from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)

from aichiver.site_ai.authoring.tools.draft_files import (
    DRAFT_PATCH_CARDINALITY_RECOVERY,
)


@pytest.fixture
def tool_executor(postgres_database_engine: Engine):
    session = sessionmaker(bind=postgres_database_engine, future=True)()
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
        live_fetch_provenance=LiveFetchProvenance.create(apex_hostname="example.test"),
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        yield execute
    finally:
        session.close()


def _draft_executor(root: Path, engine: Engine):
    session = sessionmaker(bind=engine, future=True)()
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        package_path=str(root),
        candidate_knowledge_baseline={},
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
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
        "AICHIVER_DATABASE_URL=mysql://envuser:envpass@db.internal/archive; "
        + "x" * 500
    )
    failure = RuntimeError(raw_message)

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail)
    caplog.set_level(logging.ERROR, logger=tool_facade.__name__)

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

    assert not [item for item in caplog.records if item.name == tool_facade.__name__]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    userinfo_failure = ValueError(
        "target rejected: https://alice:p@ss@example.test/private"
    )

    def fail_userinfo(*_args, **_kwargs):
        raise userinfo_failure

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail_userinfo)
    userinfo_result = tool_executor("query_apex_urls", {})
    assert userinfo_result["error"] == "model_visible_leakage_blocked"
    assert "alice:p@ss" not in json.dumps(userinfo_result)
    assert not [item for item in caplog.records if item.name == tool_facade.__name__]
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

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail)
    root_logger = logging.getLogger()
    module_logger = logging.getLogger(tool_facade.__name__)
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
    caplog.set_level(logging.ERROR, logger=tool_facade.__name__)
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
    assert not [item for item in caplog.records if item.name == tool_facade.__name__]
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

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail)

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

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail)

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

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail)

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

    monkeypatch.setattr(tool_queries_apex, "_query_apex_urls", fail)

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
        tool_queries_apex,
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
        tool_queries_apex,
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
