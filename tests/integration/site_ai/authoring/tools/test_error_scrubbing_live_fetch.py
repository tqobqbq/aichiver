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
def test_live_fetch_model_copy_redacts_minified_assignment_false_positives(
    tool_executor,
    monkeypatch,
) -> None:
    body = "before-route;secret=e;middle-route;" "secret=client.current();after-route"
    raw_payload = _live_body_payload(body)
    original = json.loads(json.dumps(raw_payload))
    monkeypatch.setattr(
        tool_live_fetch,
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
    assert "body_sha256" not in result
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
    monkeypatch.setattr(tool_live_fetch, "require_http_url_syntax", lambda _url: None)
    monkeypatch.setattr(tool_live_fetch, "apex_throttle", lambda: throttle)
    monkeypatch.setattr(
        "aichiver.capture.requests_capture.fetch_url",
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
    assert "body_sha256" not in result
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
        tool_live_fetch,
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
        tool_live_fetch,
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

    monkeypatch.setattr(tool_live_fetch, "fetch_live_url", fetch)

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
    assert "body_sha256" not in initial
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
        tool_live_fetch,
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
        tool_live_fetch,
        "fetch_live_url",
        lambda *_args, **_kwargs: raw_payload,
    )

    result = tool_executor("fetch_live_url", {"url": "https://example.test/entry"})

    assert result["status"] == "error"
    assert result["error"] == "model_visible_leakage_blocked"
    assert userinfo not in repr(result)
