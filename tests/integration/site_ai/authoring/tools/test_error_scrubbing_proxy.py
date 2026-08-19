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
def test_non_fetch_tool_body_named_field_still_hard_blocks_assignment(
    tool_executor,
    monkeypatch,
) -> None:
    raw_body = "before;secret=e;after"
    monkeypatch.setattr(
        tool_queries_apex,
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
    from aichiver.db.models import ProxyEndpoint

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
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_dispatch,
        "invoke_site_ai_tool",
        lambda *_args, **_kwargs: {"status": "ok", "value": leaked_value},
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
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
    from aichiver.db.models import ProxyEndpoint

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
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_dispatch,
        "invoke_site_ai_tool",
        lambda *_args, **_kwargs: payload,
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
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
    from aichiver.db.models import ProxyEndpoint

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
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_dispatch,
        "invoke_site_ai_tool",
        lambda *_args, **_kwargs: public_payload,
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        assert execute("query_apex_urls", {}) == public_payload
    finally:
        session.close()


def test_proxy_fragment_scan_continues_after_malformed_endpoint(
    monkeypatch,
    postgres_database_engine: Engine,
) -> None:
    from aichiver.db.models import ProxyEndpoint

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
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    monkeypatch.setattr(
        tool_dispatch,
        "invoke_site_ai_tool",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "value": "172.27.176.1",
        },
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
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
    context = SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
        candidate_knowledge_baseline={},
    )
    execute = tool_facade.build_site_ai_tool_executor(context)
    assert execute is not None
    try:
        result = execute("query_apex_urls", {})
    finally:
        session.close()

    assert result == {
        "status": "error",
        "error": "model_visibility_scan_unavailable",
    }
