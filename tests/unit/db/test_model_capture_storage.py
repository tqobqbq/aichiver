"""Capture rows, archive indexes, and artifact storage identity contracts."""

from __future__ import annotations

import pytest
from sqlalchemy import CheckConstraint
from sqlalchemy.dialects import postgresql

from aichiver.artifact_identity import pack_artifact_content_key
from aichiver.artifact_locator import pack_artifact_id
from aichiver.db.models import Artifact, Base
from tests.unit.db.schema_support import index_columns, unique_columns


def test_archive_captures_do_not_store_script_provenance() -> None:
    for table_name in ("get_captures", "post_captures"):
        columns = Base.metadata.tables[table_name].c
        assert "script_id" not in columns
        assert "artifact_processor_script_id" not in columns
        assert "package_id" not in columns


def test_archive_capture_rows_store_only_finalized_capture_facts() -> None:
    get_capture = Base.metadata.tables["get_captures"]
    assert list(get_capture.c.keys()) == [
        "id",
        "artifact_id",
        "url_id",
        "content_type_code",
        "proxy_endpoint_id",
        "http_status",
        "final_url_override",
    ]
    post_capture = Base.metadata.tables["post_captures"]
    assert list(post_capture.c.keys()) == [
        "id",
        "request_artifact_id",
        "response_artifact_id",
        "url_id",
        "content_type_code",
        "proxy_endpoint_id",
        "http_status",
        "final_url_override",
    ]
    for table in (get_capture, post_capture):
        assert {"status", "trigger_type", "created_at", "updated_at"}.isdisjoint(
            table.c.keys()
        )
        assert table.c.id.autoincrement is False
        assert table.c.id.server_default is None
        assert not table.foreign_keys
        assert {
            constraint.name
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        } == set()


def test_fresh_schema_keeps_only_query_backed_archive_indexes() -> None:
    assert index_columns("artifacts") == set()
    assert index_columns("get_urls") == set()
    assert index_columns("post_urls") == set()
    assert index_columns("get_captures") == {
        ("url_id", "id"),
        ("artifact_id", "id"),
    }
    assert index_columns("post_captures") == {
        ("url_id", "id"),
        ("request_artifact_id", "url_id", "id"),
        ("response_artifact_id", "id"),
    }
    assert ("subdomain",) not in index_columns("full_domains")
    assert index_columns("topic_term_candidates") == set()


def test_artifact_identity_uses_one_native_fixed_width_uuid() -> None:
    table = Base.metadata.tables["artifacts"]
    assert list(table.c.keys()) == ["id", "created_at", "content_key"]
    assert {"file_id", "offset", "size_bytes", "content_hash"}.isdisjoint(
        table.c.keys()
    )
    assert table.c.id.autoincrement is False
    assert table.c.id.identity is None
    assert not table.foreign_keys
    assert not {
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert isinstance(table.c.content_key.type, postgresql.UUID)
    assert table.c.content_key.type.as_uuid is True
    assert unique_columns("artifacts") == {("content_key",)}


def test_artifact_exposes_read_only_unpacked_identity_properties() -> None:
    digest = bytes.fromhex("00112233445566778899aabbccddeeff")
    artifact = Artifact(
        id=pack_artifact_id(7, 19),
        content_key=pack_artifact_content_key(
            size_bytes=123,
            content_hash=digest,
        ),
    )

    assert artifact.file_id == 7
    assert artifact.offset == 19
    assert artifact.size_bytes == 123
    assert artifact.content_hash == digest[:11]
    with pytest.raises(AttributeError):
        artifact.size_bytes = 456  # type: ignore[misc]
    with pytest.raises(AttributeError):
        artifact.content_hash = b"x" * 11  # type: ignore[misc]
