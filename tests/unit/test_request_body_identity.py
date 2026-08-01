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

    assert "urls" not in models.Base.metadata.tables
    assert "request_method_codes" not in models.Base.metadata.tables

    get_url_table = models.Base.metadata.tables["get_urls"]
    for retired_column in ("method_code", "request_body_id", "request_retry_safe", "idempotency_key", "state"):
        assert retired_column not in get_url_table.c
    assert {str(foreign_key.target_fullname) for foreign_key in get_url_table.foreign_keys} == {
        "full_domains.id",
        "scheme_codes.id",
    }
    get_url_unique_constraints = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in get_url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert get_url_unique_constraints == {
        "uq_get_urls_identity": ("full_domain_id", "scheme_code", "path"),
    }
    assert not [index for index in get_url_table.indexes if index.unique]

    post_url_table = models.Base.metadata.tables["post_urls"]
    assert set(post_url_table.c.keys()) == {
        "id",
        "full_domain_id",
        "scheme_code",
        "path",
        "request_content_type_code",
        "original_url",
        "created_at",
        "updated_at",
        "deleted_at",
        "is_deleted",
    }
    assert post_url_table.c.request_content_type_code.nullable is False
    assert {str(foreign_key.target_fullname) for foreign_key in post_url_table.foreign_keys} == {
        "full_domains.id",
        "scheme_codes.id",
        "content_type_codes.id",
    }
    post_url_unique_constraints = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in post_url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert post_url_unique_constraints == {
        "uq_post_urls_identity": ("full_domain_id", "scheme_code", "path", "request_content_type_code"),
    }

    post_capture_table = models.Base.metadata.tables["post_captures"]
    assert post_capture_table.c.request_body_id.nullable is False
    assert "request_artifact_id" not in post_capture_table.c
    assert "request_content_type_code" not in post_capture_table.c
    assert {str(foreign_key.target_fullname) for foreign_key in post_capture_table.c.url_id.foreign_keys} == {
        "post_urls.id"
    }
    assert {
        str(foreign_key.target_fullname) for foreign_key in post_capture_table.c.request_body_id.foreign_keys
    } == {"request_bodies.id"}
    assert any(
        tuple(column.name for column in index.columns) == ("request_body_id", "url_id")
        for index in post_capture_table.indexes
    )
    # The request body is endpoint-independent now: no composite FK ties
    # (url_id, request_body_id) back to the url row.
    assert all(
        len(constraint.columns) == 1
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
def test_store_artifact_rejects_soft_deleted_missing_or_corrupt_packfile_slice(
    request_identity_db,
    damage,
) -> None:
    db, storage = request_identity_db
    payload = b"repair me"

    artifact = shared_storage.store_artifact(db, payload, "application/octet-stream")
    db.flush()
    original_location = artifact.storage_path
    artifact.is_deleted = True
    artifact.deleted_at = datetime.now(UTC)
    if damage == "missing":
        storage.payloads.pop(original_location)
    else:
        storage.payloads[original_location] = b"corrupt"
    db.flush()

    with pytest.raises(
        shared_storage.ArtifactReuseIntegrityError,
        match="unavailable|do not match",
    ):
        shared_storage.store_artifact(db, payload, "application/octet-stream")

    assert artifact.is_deleted is True
    assert artifact.deleted_at is not None
    assert artifact.storage_path == original_location
    assert storage.writes == [(payload, "application/octet-stream")]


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

    get_url = shared_storage.get_or_create_url(db, "https://example.com/items")
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.GetUrl)
        recovered_get_url = shared_storage.get_or_create_url(db, "https://example.com/items")
    assert recovered_get_url.id == get_url.id

    post_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type="application/json",
    )
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.PostUrl)
        recovered_post_url = shared_storage.get_or_create_post_url(
            db,
            "https://example.com/items",
            request_content_type="application/json",
        )
    assert recovered_post_url.id == post_url.id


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


def test_multipart_request_identity_replaces_random_boundary(request_identity_db) -> None:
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
    random_boundary_equivalent = shared_storage.get_or_create_request_body(
        db,
        b"--OtherBoundary--",
        "multipart/form-data; boundary=OtherBoundary",
    )
    different_parameter = shared_storage.get_or_create_request_body(
        db,
        b"--AaB03x--",
        "multipart/form-data; boundary=AaB03x",
    )
    first_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type="multipart/form-data; boundary=AaB03X",
    )
    random_boundary_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type="multipart/form-data; boundary=OtherBoundary",
    )

    first_code = db.get(models.ContentTypeCode, first.request_content_type_code)
    assert equivalent.id == first.id
    assert random_boundary_equivalent.id == first.id
    assert different_parameter.id == first.id
    assert random_boundary_url.id == first_url.id
    assert first_url.request_content_type_code == first.request_content_type_code
    assert first_code.name == "multipart/form-data"
    fixed = shared_storage.get_settings().multipart_boundary.encode("ascii")
    assert storage.writes == [(b"--" + fixed + b"--", "multipart/form-data")]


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


def test_get_and_post_url_identity_is_unique_at_the_database_level(request_identity_db) -> None:
    db, _storage = request_identity_db

    get_url = shared_storage.get_or_create_url(db, "https://example.com/items?page=1")
    same_get_url = shared_storage.get_or_create_url(db, "https://example.com/items?page=1")
    post_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type="application/json",
    )
    same_post_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type=" Application/JSON ",
    )

    assert same_get_url.id == get_url.id
    assert same_post_url.id == post_url.id
    db.commit()

    db.add(
        models.GetUrl(
            full_domain_id=get_url.full_domain_id,
            scheme_code=get_url.scheme_code,
            path=get_url.path,
            original_url=get_url.original_url,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()

    db.add(
        models.PostUrl(
            full_domain_id=post_url.full_domain_id,
            scheme_code=post_url.scheme_code,
            path=post_url.path,
            request_content_type_code=post_url.request_content_type_code,
            original_url=post_url.original_url,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_new_url_rows_use_the_shared_browser_wire_identity(request_identity_db) -> None:
    db, _storage = request_identity_db
    unicode_url = "https://bücher.example/über?q=红"
    canonical_url = "https://xn--bcher-kva.example/%C3%BCber?q=%E7%BA%A2"

    get_url = shared_storage.get_or_create_url(db, unicode_url)
    same_get_url = shared_storage.get_or_create_url(db, canonical_url)
    post_url = shared_storage.get_or_create_post_url(
        db,
        unicode_url,
        request_content_type="application/json",
    )

    assert get_url.id == same_get_url.id
    assert get_url.original_url == canonical_url
    assert post_url.original_url == canonical_url


def test_request_artifact_content_type_is_inferred_through_request_body(request_identity_db) -> None:
    db, _storage = request_identity_db
    request_body = shared_storage.get_or_create_request_body(db, b'{"page": 1}', "application/json")
    post_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type="application/json",
    )
    db.add(
        models.PostCapture(
            url_id=post_url.id,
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


def test_url_identity_distinguishes_non_default_ports_and_post_content_types(request_identity_db) -> None:
    db, _storage = request_identity_db

    implicit_https = shared_storage.get_or_create_url(db, "https://example.com/items?page=1")
    explicit_https_default = shared_storage.get_or_create_url(db, "https://example.com:443/items?page=1")
    alternate_https = shared_storage.get_or_create_url(db, "https://example.com:8443/items?page=1")
    other_https_port = shared_storage.get_or_create_url(db, "https://example.com:9443/items?page=1")
    implicit_http = shared_storage.get_or_create_url(db, "http://example.com/items?page=1")
    explicit_http_default = shared_storage.get_or_create_url(db, "http://example.com:80/items?page=1")
    alternate_http = shared_storage.get_or_create_url(db, "http://example.com:8080/items?page=1")

    json_post = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type="application/json",
    )
    explicit_default_json_post = shared_storage.get_or_create_post_url(
        db,
        "https://example.com:443/items?page=1",
        request_content_type="application/json",
    )
    form_post = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type="application/x-www-form-urlencoded",
    )
    alternate_port_json_post = shared_storage.get_or_create_post_url(
        db,
        "https://example.com:8443/items?page=1",
        request_content_type="application/json",
    )

    assert explicit_https_default.id == implicit_https.id
    assert explicit_http_default.id == implicit_http.id
    assert len({implicit_https.id, alternate_https.id, other_https_port.id}) == 3
    assert alternate_http.id != implicit_http.id
    assert explicit_default_json_post.id == json_post.id
    assert form_post.id != json_post.id
    assert alternate_port_json_post.id != json_post.id
    assert implicit_https.path == "/items?page=1"
    assert alternate_https.path == "@port=8443:/items?page=1"
    assert alternate_port_json_post.path == "@port=8443:/items?page=1"

    db.commit()
    db.expire_all()
    assert db.get(models.GetUrl, alternate_https.id).original_url == "https://example.com:8443/items?page=1"
    assert db.get(models.GetUrl, other_https_port.id).original_url == "https://example.com:9443/items?page=1"
    assert (
        db.get(models.PostUrl, alternate_port_json_post.id).original_url
        == "https://example.com:8443/items?page=1"
    )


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
        models.ApexDomain,
        models.FullDomain,
        models.GetUrl,
        models.PostUrl,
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


def test_url_ingress_rejects_unsupported_transport_and_malformed_urls(request_identity_db) -> None:
    db, _storage = request_identity_db

    with pytest.raises(ValueError, match="http or https"):
        shared_storage.get_or_create_url(db, "ftp://example.com/archive")
    with pytest.raises(ValueError, match="hostname"):
        shared_storage.get_or_create_url(db, "https:///archive")
    with pytest.raises(ValueError, match="port"):
        shared_storage.get_or_create_url(db, "https://example.com:99999/archive")
    with pytest.raises(ValueError, match="userinfo"):
        shared_storage.get_or_create_url(db, "https://user:secret@example.com/archive")
    with pytest.raises(ValueError, match="non-empty string"):
        shared_storage.get_or_create_url(db, "")
    with pytest.raises(ValueError, match="whitespace or control characters"):
        shared_storage.get_or_create_url(db, " https://example.com/archive")
    with pytest.raises(ValueError, match="whitespace or control characters"):
        shared_storage.get_or_create_url(db, "https://example.com/archive\n")
    with pytest.raises(ValueError, match="whitespace or control characters"):
        shared_storage.get_or_create_url(db, "https://example.com/arch\tive")
    with pytest.raises(ValueError, match="http or https"):
        shared_storage.ingest_discovered_url(db, "ftp://example.com/archive")
    with pytest.raises(ValueError, match="http or https"):
        shared_storage.get_or_create_post_url(
            db,
            "ftp://example.com/archive",
            request_content_type="application/json",
        )
    with pytest.raises(ValueError, match="content type must not be empty"):
        shared_storage.get_or_create_post_url(db, "https://example.com/archive", request_content_type="")

    assert db.query(models.SchemeCode).count() == 0
    assert db.query(models.ApexDomain).count() == 0
    assert db.query(models.FullDomain).count() == 0
    assert db.query(models.GetUrl).count() == 0
    assert db.query(models.PostUrl).count() == 0

    discovered = shared_storage.ingest_discovered_url(db, "https://example.com:8443/archive")
    assert isinstance(discovered, models.GetUrl)
    assert discovered.original_url == "https://example.com:8443/archive"
    assert discovered.path == "@port=8443:/archive"
    assert discovered.first_seen_at is not None
    assert discovered.last_seen_at is not None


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
