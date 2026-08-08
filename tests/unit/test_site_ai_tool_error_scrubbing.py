from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import Base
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


def _draft_executor(root: Path):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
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
    return execute, session, engine


def test_draft_read_audits_full_tree_before_returning_safe_partial_source(
    tmp_path: Path,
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
    execute, session, engine = _draft_executor(tmp_path)
    try:
        result = execute(
            "read_draft_files",
            {"files": [{"path": "repair.py", "offset": offset}]},
        )
    finally:
        session.close()
        engine.dispose()

    assert result["status"] == "ok"
    assert "token = scope.set(value)" in result["items"][0]["content"]


def test_draft_read_blocks_partial_source_when_full_tree_contains_credential(
    tmp_path: Path,
) -> None:
    (tmp_path / "repair.py").write_text(
        'token = "visible-value"\nSAFE = 1\n',
        encoding="utf-8",
    )
    execute, session, engine = _draft_executor(tmp_path)
    try:
        result = execute(
            "read_draft_files",
            {"files": [{"path": "repair.py", "offset": 24}]},
        )
    finally:
        session.close()
        engine.dispose()

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"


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
    assert userinfo_result["error"] == "model_visible_leakage_blocked"
    assert "alice:p@ss" not in json.dumps(userinfo_result)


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
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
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
        engine.dispose()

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
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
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
        engine.dispose()

    assert result["error"] == "model_visible_leakage_blocked"
    assert "10808" not in repr(result)
    assert "proxy-user" not in repr(result)


def test_dispatch_allows_proxy_fragment_collisions_in_normal_content(
    monkeypatch,
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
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
        engine.dispose()


def test_proxy_fragment_scan_continues_after_malformed_endpoint(
    monkeypatch,
) -> None:
    from webarchiver.db.models import ProxyEndpoint

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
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
        engine.dispose()

    assert result["error"] == "model_visible_leakage_blocked"
    assert "172.27.176.1" not in repr(result)


def test_proxy_inventory_failure_blocks_the_model_tool_boundary(
    monkeypatch,
) -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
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
        engine.dispose()

    assert result == {
        "status": "error",
        "error": "model_visibility_scan_unavailable",
    }
