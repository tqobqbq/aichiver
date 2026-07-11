from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import ForeignKeyConstraint, Text, UniqueConstraint, create_engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import webarchiver.db.models as models
import webarchiver.storage.shared as shared_storage
from webarchiver.http_content_type import normalize_content_type_header
from webarchiver.site_ai.tool_queries_sql import _infer_artifact_content_type


def _hide_first_query_result(monkeypatch, db: Session, model: type) -> None:
    real_query = db.query
    hidden = False

    def query(requested_model):
        actual = real_query(requested_model)
        if requested_model is not model:
            return actual

        class HiddenOnceQuery:
            def filter(self, *criteria):
                self.actual = actual.filter(*criteria)
                return self

            def one_or_none(self):
                nonlocal hidden
                if not hidden:
                    hidden = True
                    return None
                return self.actual.one_or_none()

        return HiddenOnceQuery()

    monkeypatch.setattr(db, "query", query)


class _PackStorage:
    def __init__(self) -> None:
        self.writes: list[tuple[bytes, str | None]] = []
        self.payloads: dict[str, bytes] = {}

    def put_bytes(self, data: bytes, *, db, content_hash: str, content_type: str | None):
        _ = db, content_hash
        self.writes.append((data, content_type))
        offset = len(self.writes) * 100
        self.payloads[f"artifact-pack://1/{offset}/{len(data)}"] = data
        return SimpleNamespace(file_id=1, offset=offset)

    def get_bytes(self, key: str) -> bytes:
        try:
            return self.payloads[key]
        except KeyError as exc:
            raise FileNotFoundError(key) from exc


@pytest.fixture
def request_identity_db(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    models.Base.metadata.create_all(engine)
    storage = _PackStorage()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    with Session(engine) as db:
        db.add_all(
            [
                models.ArtifactFile(id=1, written_bytes=0),
                models.CrawlerScript(id=1, script_path="scripts/site_packages/0/0.py"),
            ]
        )
        db.commit()
        yield db, storage
    engine.dispose()


def test_request_body_and_url_identity_schema_is_canonical_and_cross_dialect() -> None:
    content_type_table = models.Base.metadata.tables["content_type_codes"]
    assert isinstance(content_type_table.c.name.type, Text)

    request_body_table = models.Base.metadata.tables.get("request_bodies")
    assert request_body_table is not None
    assert set(request_body_table.c.keys()) == {
        "id",
        "artifact_id",
        "request_content_type_code",
    }
    assert request_body_table.c.artifact_id.nullable is False
    assert request_body_table.c.request_content_type_code.nullable is False
    assert {str(foreign_key.target_fullname) for foreign_key in request_body_table.foreign_keys} == {
        "artifacts.id",
        "content_type_codes.id",
    }
    unique_column_sets = {
        tuple(column.name for column in constraint.columns)
        for constraint in request_body_table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert ("artifact_id", "request_content_type_code") in unique_column_sets

    full_domain_table = models.Base.metadata.tables["full_domains"]
    full_domain_unique_indexes = [index for index in full_domain_table.indexes if index.unique]
    assert {tuple(column.name for column in index.columns) for index in full_domain_unique_indexes} == {
        ("apex_domain_id",),
        ("apex_domain_id", "subdomain"),
    }
    for index in full_domain_unique_indexes:
        assert index.dialect_options["postgresql"]["where"] is not None
        assert index.dialect_options["sqlite"]["where"] is not None

    url_table = models.Base.metadata.tables["urls"]
    assert url_table.c.request_body_id.nullable is True
    assert url_table.c.request_retry_safe.nullable is False
    assert url_table.c.idempotency_key.nullable is True
    assert {foreign_key.target_fullname for foreign_key in url_table.c.request_body_id.foreign_keys} == {
        "request_bodies.id"
    }
    unique_indexes = [index for index in url_table.indexes if index.unique]
    assert {tuple(column.name for column in index.columns) for index in unique_indexes} == {
        ("full_domain_id", "scheme_code", "method_code", "path"),
        (
            "full_domain_id",
            "scheme_code",
            "method_code",
            "path",
            "request_body_id",
            "request_retry_safe",
        ),
        (
            "full_domain_id",
            "scheme_code",
            "method_code",
            "path",
            "request_body_id",
            "idempotency_key",
        ),
    }
    for index in unique_indexes:
        assert index.dialect_options["postgresql"]["where"] is not None
        assert index.dialect_options["sqlite"]["where"] is not None

    assert any(
        tuple(column.name for column in constraint.columns) == ("id", "request_body_id")
        for constraint in url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    )

    post_capture_table = models.Base.metadata.tables["post_captures"]
    assert post_capture_table.c.request_body_id.nullable is False
    assert "request_artifact_id" not in post_capture_table.c
    assert "request_content_type_code" not in post_capture_table.c
    assert any(
        tuple(column.name for column in index.columns) == ("request_body_id", "url_id")
        for index in post_capture_table.indexes
    )
    assert any(
        tuple(column.name for column in constraint.columns) == ("url_id", "request_body_id")
        and tuple(element.target_fullname for element in constraint.elements)
        == ("urls.id", "urls.request_body_id")
        for constraint in post_capture_table.constraints
        if isinstance(constraint, ForeignKeyConstraint)
    )


def test_get_or_create_request_body_reuses_only_matching_bytes_and_content_type(request_identity_db) -> None:
    db, storage = request_identity_db
    helper = getattr(shared_storage, "get_or_create_request_body")

    json_body = helper(db, b'{"page": 1}', "Application/JSON")
    same_json_body = helper(db, b'{"page": 1}', " application/json ")
    text_body = helper(db, b'{"page": 1}', "text/plain")
    other_json_body = helper(db, b'{"page": 2}', "application/json")
    empty_json_body = helper(db, b"", "application/json")

    assert same_json_body.id == json_body.id
    assert text_body.id != json_body.id
    assert text_body.artifact_id == json_body.artifact_id
    assert other_json_body.artifact_id != json_body.artifact_id
    assert empty_json_body.artifact_id is not None
    assert db.get(models.Artifact, empty_json_body.artifact_id).size_bytes == 0
    assert storage.writes == [
        (b'{"page": 1}', "application/json"),
        (b'{"page": 2}', "application/json"),
        (b"", "application/json"),
    ]


def test_store_artifact_revives_soft_deleted_content_without_rewriting_packfile(
    request_identity_db,
) -> None:
    db, storage = request_identity_db
    payload = b"durable payload"

    artifact = shared_storage.store_artifact(db, payload, "application/octet-stream")
    db.flush()
    original_location = (artifact.file_id, artifact.offset, artifact.size_bytes, artifact.content_hash)
    artifact.is_deleted = True
    artifact.deleted_at = datetime.now(UTC)
    db.flush()

    revived = shared_storage.store_artifact(db, payload, "application/octet-stream")
    db.flush()

    assert revived.id == artifact.id
    assert revived.is_deleted is False
    assert revived.deleted_at is None
    assert (revived.file_id, revived.offset, revived.size_bytes, revived.content_hash) == original_location
    assert storage.writes == [(payload, "application/octet-stream")]


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_store_artifact_repairs_soft_deleted_missing_or_corrupt_packfile_slice(
    request_identity_db,
    damage,
) -> None:
    db, storage = request_identity_db
    payload = b"repair me"

    artifact = shared_storage.store_artifact(db, payload, "application/octet-stream")
    db.flush()
    original_id = artifact.id
    original_location = artifact.storage_path
    artifact.is_deleted = True
    artifact.deleted_at = datetime.now(UTC)
    if damage == "missing":
        storage.payloads.pop(original_location)
    else:
        storage.payloads[original_location] = b"corrupt"
    db.flush()

    revived = shared_storage.store_artifact(db, payload, "application/octet-stream")
    db.flush()

    assert revived.id == original_id
    assert revived.is_deleted is False
    assert revived.deleted_at is None
    assert revived.storage_path != original_location
    assert storage.get_bytes(revived.storage_path) == payload
    assert storage.writes == [
        (payload, "application/octet-stream"),
        (payload, "application/octet-stream"),
    ]


def test_request_content_type_rejects_unpersistable_values_before_artifact_write(
    request_identity_db,
) -> None:
    db, storage = request_identity_db

    invalid_values = (
        "textplain",
        "text/plain\r\nx-injected: yes",
        "application/" + ("x" * 244),
    )
    for value in invalid_values:
        with pytest.raises(ValueError, match="Content-Type"):
            shared_storage.get_or_create_request_body(db, b"payload", value)

    assert storage.writes == []
    assert db.query(models.Artifact).count() == 0
    assert db.query(models.ContentTypeCode).count() == 0


def test_get_or_create_helpers_recover_from_concurrent_unique_conflicts(
    request_identity_db,
    monkeypatch,
) -> None:
    db, _storage = request_identity_db
    payload = b'{"page": 1}'

    artifact = shared_storage.store_artifact(db, payload, "application/json")
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.Artifact)
        assert shared_storage.store_artifact(db, payload, "application/json").id == artifact.id

    request_body = shared_storage.get_or_create_request_body(db, payload, "application/json")
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.RequestBody)
        recovered_body = shared_storage.get_or_create_request_body(db, payload, "application/json")
    assert recovered_body.id == request_body.id

    url = shared_storage.get_or_create_url(
        db,
        "https://example.com/items",
        "post",
        request_body_id=request_body.id,
    )
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.Url)
        recovered_url = shared_storage.get_or_create_url(
            db,
            "https://example.com/items",
            "post",
            request_body_id=request_body.id,
        )
    assert recovered_url.id == url.id


def test_root_and_subdomain_full_domain_identity_is_unique_and_race_safe(
    request_identity_db,
    monkeypatch,
) -> None:
    db, _storage = request_identity_db

    root = shared_storage.get_or_create_full_domain(db, "https://example.com/")
    subdomain = shared_storage.get_or_create_full_domain(db, "https://www.example.com/")
    db.commit()
    root_id = root.id
    apex_domain_id = root.apex_domain_id

    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.FullDomain)
        recovered_root = shared_storage.get_or_create_full_domain(db, "https://example.com/other")

    assert recovered_root.id == root_id
    assert subdomain.id != root_id

    db.add(models.FullDomain(apex_domain_id=apex_domain_id, subdomain=None))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()

    db.add(models.FullDomain(apex_domain_id=apex_domain_id, subdomain="www"))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_request_content_type_preserves_case_sensitive_parameter_values(request_identity_db) -> None:
    db, storage = request_identity_db

    first = shared_storage.get_or_create_request_body(
        db,
        b"--AaB03X--",
        "Multipart/Form-Data; Boundary=AaB03X",
    )
    equivalent = shared_storage.get_or_create_request_body(
        db,
        b"--AaB03X--",
        'multipart/form-data; boundary="AaB03X"',
    )
    different = shared_storage.get_or_create_request_body(
        db,
        b"--AaB03X--",
        "multipart/form-data; boundary=AaB03x",
    )

    first_code = db.get(models.ContentTypeCode, first.request_content_type_code)
    different_code = db.get(models.ContentTypeCode, different.request_content_type_code)
    assert equivalent.id == first.id
    assert different.id != first.id
    assert first_code.name == 'multipart/form-data; boundary="AaB03X"'
    assert different_code.name == 'multipart/form-data; boundary="AaB03x"'
    assert storage.writes == [(b"--AaB03X--", 'multipart/form-data; boundary="AaB03X"')]


def test_response_content_type_codebook_accepts_normalized_values_longer_than_request_limit(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    response_content_type = "text/plain; profile=" + ("x" * 300)

    code_id = shared_storage.content_type_codes.get_or_create(db, response_content_type)
    db.flush()

    stored_name = db.get(models.ContentTypeCode, code_id).name
    assert stored_name == normalize_content_type_header(response_content_type)
    assert len(stored_name) > 255


def test_get_or_create_url_enforces_method_body_combinations_and_partial_uniqueness(request_identity_db) -> None:
    db, _storage = request_identity_db
    request_body = shared_storage.get_or_create_request_body(db, b"", "application/json")
    other_request_body = shared_storage.get_or_create_request_body(db, b"{}", "application/json")

    get_url = shared_storage.get_or_create_url(db, "https://example.com/items?page=1")
    same_get_url = shared_storage.get_or_create_url(db, "https://example.com/items?page=1", "GET")
    post_url = shared_storage.get_or_create_url(
        db,
        "https://example.com/items?page=1",
        "POST",
        request_body_id=request_body.id,
    )
    same_post_url = shared_storage.get_or_create_url(
        db,
        "https://example.com/items?page=1",
        "post",
        request_body_id=request_body.id,
    )
    other_post_url = shared_storage.get_or_create_url(
        db,
        "https://example.com/items?page=1",
        "post",
        request_body_id=other_request_body.id,
    )

    assert same_get_url.id == get_url.id
    assert same_post_url.id == post_url.id
    assert post_url.id != get_url.id
    assert other_post_url.id != post_url.id
    assert get_url.request_body_id is None
    assert post_url.request_body_id == request_body.id

    with pytest.raises(ValueError, match="GET"):
        shared_storage.get_or_create_url(
            db,
            "https://example.com/items?page=2",
            "get",
            request_body_id=request_body.id,
        )
    with pytest.raises(ValueError, match="POST"):
        shared_storage.get_or_create_url(db, "https://example.com/items?page=2", "post")

    db.commit()
    get_identity = {
        "full_domain_id": get_url.full_domain_id,
        "scheme_code": get_url.scheme_code,
        "method_code": get_url.method_code,
        "path": get_url.path,
    }
    post_identity = {
        "full_domain_id": post_url.full_domain_id,
        "scheme_code": post_url.scheme_code,
        "method_code": post_url.method_code,
        "path": post_url.path,
        "request_body_id": post_url.request_body_id,
    }

    db.add(models.Url(**get_identity, original_url=get_url.original_url, request_body_id=None))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()

    db.add(models.Url(**post_identity, original_url=post_url.original_url))
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_post_url_identity_includes_replay_policy_and_idempotency_key(request_identity_db) -> None:
    db, _storage = request_identity_db
    body = shared_storage.get_or_create_request_body(db, b"{}", "application/json")

    unsafe = shared_storage.get_or_create_url(
        db,
        "https://example.com/commit",
        "post",
        request_body_id=body.id,
    )
    explicit_safe = shared_storage.get_or_create_url(
        db,
        "https://example.com/commit",
        "post",
        request_body_id=body.id,
        request_retry_safe=True,
    )
    keyed_first = shared_storage.get_or_create_url(
        db,
        "https://example.com/commit",
        "post",
        request_body_id=body.id,
        idempotency_key="operation-1",
    )
    keyed_same = shared_storage.get_or_create_url(
        db,
        "https://example.com/commit",
        "post",
        request_body_id=body.id,
        idempotency_key="operation-1",
    )
    keyed_other = shared_storage.get_or_create_url(
        db,
        "https://example.com/commit",
        "post",
        request_body_id=body.id,
        idempotency_key="operation-2",
    )

    assert len({unsafe.id, explicit_safe.id, keyed_first.id, keyed_other.id}) == 4
    assert keyed_same.id == keyed_first.id
    assert unsafe.request_retry_safe is False
    assert explicit_safe.request_retry_safe is True
    assert keyed_first.request_retry_safe is True
    assert keyed_first.idempotency_key == "operation-1"

    with pytest.raises(ValueError, match="GET request cannot"):
        shared_storage.get_or_create_url(
            db,
            "https://example.com/commit",
            "get",
            request_retry_safe=True,
        )
    with pytest.raises(ValueError, match="control characters"):
        shared_storage.get_or_create_url(
            db,
            "https://example.com/commit",
            "post",
            request_body_id=body.id,
            idempotency_key="bad\rkey",
        )


def test_post_capture_request_body_must_match_url_request_identity(request_identity_db) -> None:
    db, _storage = request_identity_db
    first_body = shared_storage.get_or_create_request_body(db, b'{"page": 1}', "application/json")
    other_body = shared_storage.get_or_create_request_body(db, b'{"page": 2}', "application/json")
    url = shared_storage.get_or_create_url(
        db,
        "https://example.com/items",
        "post",
        request_body_id=first_body.id,
    )

    db.add(
        models.PostCapture(
            url_id=url.id,
            script_id=1,
            request_body_id=other_body.id,
            response_artifact_id=None,
            content_type_code=None,
            final_url="https://example.com/items",
            is_deleted=False,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_request_artifact_content_type_is_inferred_through_request_body(request_identity_db) -> None:
    db, _storage = request_identity_db
    request_body = shared_storage.get_or_create_request_body(db, b'{"page": 1}', "application/json")
    url = shared_storage.get_or_create_url(
        db,
        "https://example.com/items",
        "post",
        request_body_id=request_body.id,
    )
    db.add(
        models.PostCapture(
            url_id=url.id,
            script_id=1,
            request_body_id=request_body.id,
            response_artifact_id=None,
            content_type_code=None,
            final_url="https://example.com/items",
            is_deleted=False,
        )
    )
    db.flush()

    assert _infer_artifact_content_type(SimpleNamespace(db=db), request_body.artifact_id) == "application/json"


def test_url_identity_distinguishes_non_default_ports_for_get_and_post(request_identity_db) -> None:
    db, _storage = request_identity_db
    request_body = shared_storage.get_or_create_request_body(db, b'{"page": 1}', "application/json")

    implicit_https = shared_storage.get_or_create_url(db, "https://example.com/items?page=1")
    explicit_https_default = shared_storage.get_or_create_url(db, "https://example.com:443/items?page=1")
    alternate_https = shared_storage.get_or_create_url(db, "https://example.com:8443/items?page=1")
    other_https_port = shared_storage.get_or_create_url(db, "https://example.com:9443/items?page=1")
    implicit_http = shared_storage.get_or_create_url(db, "http://example.com/items?page=1")
    explicit_http_default = shared_storage.get_or_create_url(db, "http://example.com:80/items?page=1")
    alternate_http = shared_storage.get_or_create_url(db, "http://example.com:8080/items?page=1")

    implicit_post = shared_storage.get_or_create_url(
        db,
        "https://example.com/items?page=1",
        "post",
        request_body_id=request_body.id,
    )
    explicit_default_post = shared_storage.get_or_create_url(
        db,
        "https://example.com:443/items?page=1",
        "post",
        request_body_id=request_body.id,
    )
    alternate_post = shared_storage.get_or_create_url(
        db,
        "https://example.com:8443/items?page=1",
        "post",
        request_body_id=request_body.id,
    )

    assert explicit_https_default.id == implicit_https.id
    assert explicit_http_default.id == implicit_http.id
    assert explicit_default_post.id == implicit_post.id
    assert len({implicit_https.id, alternate_https.id, other_https_port.id}) == 3
    assert alternate_http.id != implicit_http.id
    assert alternate_post.id != implicit_post.id
    assert implicit_https.path == "/items?page=1"
    assert alternate_https.path == "@port=8443:/items?page=1"
    assert alternate_post.path == "@port=8443:/items?page=1"

    db.commit()
    db.expire_all()
    assert db.get(models.Url, alternate_https.id).original_url == "https://example.com:8443/items?page=1"
    assert db.get(models.Url, other_https_port.id).original_url == "https://example.com:9443/items?page=1"
    assert db.get(models.Url, alternate_post.id).original_url == "https://example.com:8443/items?page=1"


def test_find_get_url_by_identity_matches_default_ports_and_host_case(request_identity_db) -> None:
    db, _storage = request_identity_db

    implicit = shared_storage.get_or_create_url(
        db,
        "https://example.com/implicit?page=1",
    )
    explicit_default = shared_storage.get_or_create_url(
        db,
        "https://example.com:443/explicit?page=1",
    )

    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://EXAMPLE.com:443/implicit?page=1",
        ).id
        == implicit.id
    )
    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://example.com/explicit?page=1",
        ).id
        == explicit_default.id
    )


def test_get_or_create_url_revives_soft_deleted_identity_chain(request_identity_db) -> None:
    db, _storage = request_identity_db
    target = "https://www.example.com/revive?page=1"

    url_row = shared_storage.get_or_create_url(db, target)
    full_domain = db.get(models.FullDomain, url_row.full_domain_id)
    apex_domain = db.get(models.ApexDomain, full_domain.apex_domain_id)
    db.flush()
    original_ids = (apex_domain.id, full_domain.id, url_row.id)
    deleted_at = datetime.now(UTC)
    for row in (url_row, full_domain, apex_domain):
        row.is_deleted = True
        row.deleted_at = deleted_at
    db.commit()

    revived = shared_storage.get_or_create_url(db, target)
    db.flush()
    revived_full_domain = db.get(models.FullDomain, revived.full_domain_id)
    revived_apex_domain = db.get(models.ApexDomain, revived_full_domain.apex_domain_id)

    assert (revived_apex_domain.id, revived_full_domain.id, revived.id) == original_ids
    for row in (revived, revived_full_domain, revived_apex_domain):
        assert row.is_deleted is False
        assert row.deleted_at is None
    assert shared_storage.find_get_url_by_identity(db, target).id == revived.id


def test_reviving_unsafe_post_url_preserves_terminal_frontier_state(request_identity_db) -> None:
    db, _storage = request_identity_db
    request_body = shared_storage.get_or_create_request_body(
        db,
        b"charge=1",
        "application/x-www-form-urlencoded",
    )
    url_row = shared_storage.get_or_create_url(
        db,
        "https://example.com/charge",
        "post",
        request_body_id=request_body.id,
    )
    url_row.state = "post_completed"
    url_row.is_deleted = True
    url_row.deleted_at = datetime.now(UTC)
    db.commit()

    revived = shared_storage.get_or_create_url(
        db,
        "https://example.com/charge",
        "post",
        request_body_id=request_body.id,
    )

    assert revived.id == url_row.id
    assert revived.is_deleted is False
    assert revived.deleted_at is None
    assert revived.state == "post_completed"


def test_find_get_url_by_identity_keeps_non_default_ports_separate(request_identity_db) -> None:
    db, _storage = request_identity_db

    default = shared_storage.get_or_create_url(db, "https://example.com/items")
    alternate = shared_storage.get_or_create_url(
        db,
        "https://example.com:8443/items",
    )

    assert shared_storage.find_get_url_by_identity(
        db,
        "https://example.com:443/items",
    ).id == default.id
    assert shared_storage.find_get_url_by_identity(
        db,
        "https://EXAMPLE.com:8443/items",
    ).id == alternate.id


def test_find_get_url_by_identity_is_read_only_and_rejects_userinfo(request_identity_db) -> None:
    db, _storage = request_identity_db
    models_to_count = (
        models.SchemeCode,
        models.RequestMethodCode,
        models.ApexDomain,
        models.FullDomain,
        models.Url,
    )
    before = {model: db.query(model).count() for model in models_to_count}

    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://missing.example.net:443/not-stored",
        )
        is None
    )
    with pytest.raises(ValueError, match="userinfo"):
        shared_storage.find_get_url_by_identity(
            db,
            "https://user:secret@example.com/private",
        )

    assert {model: db.query(model).count() for model in models_to_count} == before


def test_url_ingress_rejects_unsupported_transport_method_and_body_combinations(request_identity_db) -> None:
    db, _storage = request_identity_db
    request_body = shared_storage.get_or_create_request_body(db, b"{}", "application/json")

    with pytest.raises(ValueError, match="http or https"):
        shared_storage.get_or_create_url(db, "ftp://example.com/archive")
    with pytest.raises(ValueError, match="GET or POST"):
        shared_storage.get_or_create_url(db, "https://example.com/archive", "delete")
    with pytest.raises(ValueError, match="hostname"):
        shared_storage.get_or_create_url(db, "https:///archive")
    with pytest.raises(ValueError, match="port"):
        shared_storage.get_or_create_url(db, "https://example.com:99999/archive")
    with pytest.raises(ValueError, match="userinfo"):
        shared_storage.get_or_create_url(db, "https://user:secret@example.com/archive")
    with pytest.raises(ValueError, match="GET"):
        shared_storage.ingest_discovered_url(
            db,
            "https://example.com/archive",
            "get",
            request_body_id=request_body.id,
        )
    with pytest.raises(ValueError, match="POST"):
        shared_storage.ingest_discovered_url(db, "https://example.com/archive", "post")
    with pytest.raises(ValueError, match="http or https"):
        shared_storage.ingest_discovered_url(db, "ftp://example.com/archive")
    with pytest.raises(ValueError, match="GET or POST"):
        shared_storage.ingest_discovered_url(db, "https://example.com/archive", "delete")

    assert db.query(models.SchemeCode).count() == 0
    assert db.query(models.RequestMethodCode).count() == 0
    assert db.query(models.ApexDomain).count() == 0
    assert db.query(models.FullDomain).count() == 0
    assert db.query(models.Url).count() == 0

    post = shared_storage.ingest_discovered_url(
        db,
        "https://example.com:8443/archive",
        "post",
        request_body_id=request_body.id,
    )
    assert post.original_url == "https://example.com:8443/archive"
    assert post.path == "@port=8443:/archive"
    assert post.request_body_id == request_body.id
    assert post.first_seen_at is not None
    assert post.last_seen_at is not None


class _DialectDb:
    def __init__(self, dialect_name: str) -> None:
        self._bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))
        self.executed: list[tuple[str, dict[str, object]]] = []

    def get_bind(self):
        return self._bind

    def execute(self, statement, params=None):
        self.executed.append((str(statement), dict(params or {})))


def test_artifact_content_lock_uses_transaction_advisory_lock_on_postgres() -> None:
    db = _DialectDb("postgresql")

    shared_storage._lock_artifact_content_hash(db, "ffffffffffffffff0000000000000000")

    assert db.executed == [
        ("SELECT pg_advisory_xact_lock(:lock_key)", {"lock_key": -1}),
    ]


def test_artifact_content_lock_is_a_noop_on_sqlite() -> None:
    db = _DialectDb("sqlite")

    shared_storage._lock_artifact_content_hash(db, "ffffffffffffffff0000000000000000")

    assert db.executed == []
