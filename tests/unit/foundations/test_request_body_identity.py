from __future__ import annotations

from sqlalchemy import ForeignKeyConstraint, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID

import aichiver.db.models as models

import aichiver.storage.shared as shared_storage

from aichiver.artifact_identity import pack_artifact_content_key


def test_request_artifact_and_url_identity_schema_is_canonical_on_postgresql() -> None:
    content_type_table = models.Base.metadata.tables["content_type_codes"]
    assert isinstance(content_type_table.c.name.type, Text)
    assert set(content_type_table.c.keys()) == {"id", "name"}
    assert "request_bodies" not in models.Base.metadata.tables

    full_domain_table = models.Base.metadata.tables["full_domains"]
    full_domain_unique_constraints = {
        tuple(column.name for column in constraint.columns)
        for constraint in full_domain_table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert full_domain_unique_constraints == {("apex_domain_id", "subdomain")}
    constraint = next(
        constraint
        for constraint in full_domain_table.constraints
        if isinstance(constraint, UniqueConstraint)
    )
    assert constraint.dialect_options["postgresql"]["nulls_not_distinct"] is True

    assert "urls" not in models.Base.metadata.tables
    assert "request_method_codes" not in models.Base.metadata.tables

    get_url_table = models.Base.metadata.tables["get_urls"]
    for retired_column in (
        "method_code",
        "request_body_id",
        "request_retry_safe",
        "idempotency_key",
        "scheme_code",
        "state",
    ):
        assert retired_column not in get_url_table.c
    assert {
        str(foreign_key.target_fullname) for foreign_key in get_url_table.foreign_keys
    } == set()
    get_identity = next(
        constraint
        for constraint in get_url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    )
    assert get_identity.name == "uq_get_urls_identity"
    assert tuple(column.name for column in get_identity.columns) == (
        "full_domain_id",
        "is_https",
        "path_digest",
    )
    assert isinstance(get_url_table.c.path_digest.type, PostgreSQLUUID)
    assert get_url_table.c.path_digest.type.as_uuid is True

    post_url_table = models.Base.metadata.tables["post_urls"]
    assert set(post_url_table.c.keys()) == {
        "id",
        "full_domain_id",
        "is_https",
        "path_digest",
        "path",
        "request_content_type_code",
    }
    assert post_url_table.c.request_content_type_code.nullable is False
    assert {
        str(foreign_key.target_fullname) for foreign_key in post_url_table.foreign_keys
    } == set()
    post_identity = next(
        constraint
        for constraint in post_url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    )
    assert post_identity.name == "uq_post_urls_identity"
    assert tuple(column.name for column in post_identity.columns) == (
        "full_domain_id",
        "is_https",
        "path_digest",
        "request_content_type_code",
    )
    assert isinstance(post_url_table.c.path_digest.type, PostgreSQLUUID)
    assert post_url_table.c.path_digest.type.as_uuid is True

    post_capture_table = models.Base.metadata.tables["post_captures"]
    assert post_capture_table.c.request_artifact_id.nullable is False
    assert "request_body_id" not in post_capture_table.c
    assert "request_content_type_code" not in post_capture_table.c
    assert not post_capture_table.c.url_id.foreign_keys
    assert not post_capture_table.c.request_artifact_id.foreign_keys
    assert any(
        tuple(column.name for column in index.columns)
        == ("request_artifact_id", "url_id", "id")
        for index in post_capture_table.indexes
    )
    # Request bytes are endpoint-independent artifacts: no composite FK ties
    # (url_id, request_artifact_id) back to the URL row.
    assert all(
        len(constraint.columns) == 1
        for constraint in post_capture_table.constraints
        if isinstance(constraint, ForeignKeyConstraint)
    )


class _RecordingDb:
    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, object]]] = []

    def execute(self, statement, params=None):
        self.executed.append((str(statement), dict(params or {})))


def test_artifact_content_lock_uses_transaction_advisory_lock_on_postgres() -> None:
    db = _RecordingDb()

    shared_storage._lock_artifact_content_key(
        db,
        pack_artifact_content_key(
            size_bytes=123,
            content_hash=bytes.fromhex("ffffffffffffffff0000000000000000"),
        ),
    )

    assert db.executed == [
        ("SELECT pg_advisory_xact_lock(:lock_key)", {"lock_key": -1}),
    ]
