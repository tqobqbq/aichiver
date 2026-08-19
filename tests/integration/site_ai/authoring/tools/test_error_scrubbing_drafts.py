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
