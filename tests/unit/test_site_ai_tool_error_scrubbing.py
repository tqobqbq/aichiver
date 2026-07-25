from __future__ import annotations

import logging

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.session import Base
from webarchiver.site_ai import tools as tool_surface


@pytest.fixture
def tool_executor():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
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
        yield execute
    finally:
        session.close()
        engine.dispose()


def test_dispatch_scrubs_unhandled_exception_but_keeps_host_diagnostic(
    tool_executor,
    monkeypatch,
    caplog,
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
    assert result["error"] == "RuntimeError"
    assert result["category"] == "runtime_error"
    assert len(result["message"]) <= 300
    assert "[absolute-path-redacted]" in result["message"]
    assert "[proxy-endpoint-redacted]" in result["message"]
    assert "[database-connection-redacted]" in result["message"]
    assert "[environment-value-redacted]" in result["message"]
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
        assert secret not in result["message"]

    record = next(
        item
        for item in caplog.records
        if item.name == tool_surface.__name__ and item.exc_info is not None
    )
    assert record.exc_info is not None
    assert record.exc_info[1] is failure

    userinfo_failure = ValueError(
        "target rejected: https://alice:p@ss@example.test/private"
    )

    def fail_userinfo(*_args, **_kwargs):
        raise userinfo_failure

    monkeypatch.setattr(tool_surface, "_query_apex_urls", fail_userinfo)
    userinfo_result = tool_executor("query_apex_urls", {})
    assert "[userinfo-redacted]" in userinfo_result["message"]
    assert "alice:p@ss" not in userinfo_result["message"]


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
