from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import Engine, ForeignKeyConstraint, Text, UniqueConstraint, event
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import webarchiver.db.models as models
import webarchiver.storage.shared as shared_storage
from webarchiver.artifact_identity import pack_artifact_content_key
from webarchiver.capture_identity import pack_capture_id
from webarchiver.http_content_type import normalize_content_type_header
from webarchiver.site_ai.tool_queries_sql import _infer_artifact_content_type
from webarchiver.url_identity import path_digest, reconstruct_persisted_url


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


def _reconstructed_url(db: Session, row: models.GetUrl | models.PostUrl) -> str:
    domain, apex = (
        db.query(models.FullDomain, models.ApexDomain)
        .join(
            models.ApexDomain,
            models.ApexDomain.id == models.FullDomain.apex_domain_id,
        )
        .filter(models.FullDomain.id == row.full_domain_id)
        .one()
    )
    return reconstruct_persisted_url(
        apex_hostname=apex.apex_hostname,
        subdomain=domain.subdomain,
        is_https=row.is_https,
        path=row.path,
    )


class _PackStorage:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.reads: list[str] = []
        self.payloads: dict[str, bytes] = {}

    def put_bytes(self, data: bytes, *, db):
        _ = db
        self.writes.append(data)
        offset = len(self.writes) * 100
        self.payloads[f"artifact-pack://1/{offset}/{len(data)}"] = data
        return SimpleNamespace(file_id=1, offset=offset)

    def get_bytes(self, key: str) -> bytes:
        self.reads.append(key)
        try:
            return self.payloads[key]
        except KeyError as exc:
            raise FileNotFoundError(key) from exc


@pytest.fixture
def request_identity_db(monkeypatch, postgres_database_engine: Engine):
    storage = _PackStorage()
    monkeypatch.setattr(shared_storage, "build_artifact_storage", lambda: storage)
    with Session(postgres_database_engine) as db:
        db.add(models.SiteAiPackage(id=0, is_active=True))
        db.flush()
        db.add(models.ArtifactFile(id=1, written_bytes=0))
        db.commit()
        yield db, storage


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
    get_url_unique_constraints = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in get_url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert get_url_unique_constraints == {
        "uq_get_urls_identity": ("full_domain_id", "is_https", "path_digest"),
    }
    assert not [index for index in get_url_table.indexes if index.unique]

    post_url_table = models.Base.metadata.tables["post_urls"]
    assert set(post_url_table.c.keys()) == {
        "id",
        "full_domain_id",
        "is_https",
        "path_digest",
        "path",
        "request_content_type_code",
    }
    assert isinstance(post_url_table.c.path_digest.type, PostgreSQLUUID)
    assert post_url_table.c.path_digest.type.as_uuid is True
    assert post_url_table.c.request_content_type_code.nullable is False
    assert {
        str(foreign_key.target_fullname) for foreign_key in post_url_table.foreign_keys
    } == set()
    post_url_unique_constraints = {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in post_url_table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert post_url_unique_constraints == {
        "uq_post_urls_identity": (
            "full_domain_id",
            "is_https",
            "path_digest",
            "request_content_type_code",
        ),
    }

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


def test_request_artifacts_are_content_addressed_independently_of_post_content_type(
    request_identity_db,
) -> None:
    db, storage = request_identity_db
    payload = b'{"page": 1}'

    first = shared_storage.store_artifact(db, payload, "application/json")
    same = shared_storage.store_artifact(db, payload, "text/plain")
    other = shared_storage.store_artifact(db, b'{"page": 2}', "application/json")
    empty = shared_storage.store_artifact(db, b"", "application/json")
    json_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type="Application/JSON",
    )
    text_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type="text/plain",
    )

    assert same.id == first.id
    assert other.id != first.id
    assert empty.size_bytes == 0
    assert json_url.id != text_url.id
    assert storage.writes == [
        payload,
        b'{"page": 2}',
        b"",
    ]
    assert storage.reads == []


def test_post_content_type_rejects_unpersistable_values_without_writing_artifacts(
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
            shared_storage.get_or_create_post_url(
                db,
                "https://example.com/items",
                request_content_type=value,
            )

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
        assert (
            shared_storage.store_artifact(db, payload, "application/json").id
            == artifact.id
        )
    assert _storage.reads == []

    get_url = shared_storage.get_or_create_url(db, "https://example.com/items")
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.GetUrl)
        recovered_get_url = shared_storage.get_or_create_url(
            db, "https://example.com/items"
        )
    assert recovered_get_url.id == get_url.id
    assert (
        db.query(models.GetUrlState)
        .filter(models.GetUrlState.url_id == get_url.id)
        .count()
        == 1
    )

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
        recovered_root = shared_storage.get_or_create_full_domain(
            db, "https://example.com/other"
        )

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


@pytest.mark.parametrize(
    "media_type",
    ("multipart/form-data", "application/x-boundary-stream"),
)
def test_post_url_identity_records_only_boundary_presence(
    request_identity_db,
    media_type: str,
) -> None:
    db, storage = request_identity_db

    first_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type=f"{media_type}; boundary=AaB03X",
    )
    random_boundary_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type=f"{media_type}; boundary=OtherBoundary",
    )
    already_normalized_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type=f"{media_type}; boundary",
    )

    assert random_boundary_url.id == already_normalized_url.id == first_url.id
    first_code = db.get(models.ContentTypeCode, first_url.request_content_type_code)
    assert first_code.name == f"{media_type}; boundary"
    assert "AaB03X" not in first_code.name
    assert "OtherBoundary" not in first_code.name
    assert shared_storage.get_settings().multipart_boundary not in first_code.name
    assert storage.writes == []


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


def test_get_and_post_url_identity_is_unique_at_the_database_level(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    get_url = shared_storage.get_or_create_url(db, "https://example.com/items?page=1")
    same_get_url = shared_storage.get_or_create_url(
        db, "https://example.com/items?page=1"
    )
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
    assert db.query(models.GetUrlState).count() == 1
    assert db.get(models.GetUrlState, get_url.id) is not None
    db.commit()

    db.add(
        models.GetUrl(
            full_domain_id=get_url.full_domain_id,
            is_https=get_url.is_https,
            path_digest=get_url.path_digest,
            path=get_url.path,
        )
    )
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()

    db.add(
        models.PostUrl(
            full_domain_id=post_url.full_domain_id,
            is_https=post_url.is_https,
            path_digest=post_url.path_digest,
            path=post_url.path,
            request_content_type_code=post_url.request_content_type_code,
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
    assert _reconstructed_url(db, get_url) == canonical_url
    assert _reconstructed_url(db, post_url) == canonical_url


def test_request_artifact_content_type_is_not_exposed_as_response_evidence(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    request_artifact = shared_storage.store_artifact(
        db,
        b'{"page": 1}',
        "application/json",
    )
    response_artifact = shared_storage.store_artifact(db, b"ok", "text/plain")
    post_url = shared_storage.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type="application/json",
    )
    response_content_type_code = shared_storage.content_type_codes.get_or_create(
        db,
        "text/plain",
    )
    db.add(
        models.PostCapture(
            id=pack_capture_id(1, 0, 1),
            url_id=post_url.id,
            request_artifact_id=request_artifact.id,
            response_artifact_id=response_artifact.id,
            content_type_code=response_content_type_code,
        )
    )
    db.flush()

    assert (
        _infer_artifact_content_type(
            SimpleNamespace(db=db, apex_domain_id=0),
            request_artifact.id,
        )
        is None
    )


def test_url_identity_distinguishes_non_default_ports_and_post_content_types(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    implicit_https = shared_storage.get_or_create_url(
        db, "https://example.com/items?page=1"
    )
    explicit_https_default = shared_storage.get_or_create_url(
        db, "https://example.com:443/items?page=1"
    )
    alternate_https = shared_storage.get_or_create_url(
        db, "https://example.com:8443/items?page=1"
    )
    other_https_port = shared_storage.get_or_create_url(
        db, "https://example.com:9443/items?page=1"
    )
    implicit_http = shared_storage.get_or_create_url(
        db, "http://example.com/items?page=1"
    )
    explicit_http_default = shared_storage.get_or_create_url(
        db, "http://example.com:80/items?page=1"
    )
    alternate_http = shared_storage.get_or_create_url(
        db, "http://example.com:8080/items?page=1"
    )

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

    assert _reconstructed_url(db, alternate_https) == (
        "https://example.com:8443/items?page=1"
    )
    assert _reconstructed_url(db, other_https_port) == (
        "https://example.com:9443/items?page=1"
    )
    assert _reconstructed_url(db, alternate_port_json_post) == (
        "https://example.com:8443/items?page=1"
    )


def test_find_get_url_by_identity_matches_default_ports_and_host_case(
    request_identity_db,
) -> None:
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


def test_get_and_post_identity_lookups_are_one_join_and_verify_the_full_path(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    get_url = shared_storage.get_or_create_url(
        db,
        "https://www.example.com:8443/items?b=2&a=1",
    )
    post_url = shared_storage.get_or_create_post_url(
        db,
        "https://www.example.com:8443/items?b=2&a=1",
        request_content_type="application/json",
    )
    db.commit()

    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        found_get = shared_storage.find_get_url_by_identity(
            db,
            "https://WWW.EXAMPLE.COM:8443/items?b=2&a=1",
        )
        get_statements = list(statements)
        statements.clear()
        found_post = shared_storage.find_post_url_by_identity(
            db,
            "https://www.example.com:8443/items?b=2&a=1",
            "Application/JSON",
        )
        post_statements = list(statements)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    assert found_get is not None and found_get.id == get_url.id
    assert found_post is not None and found_post.id == post_url.id
    assert len(get_statements) == 1
    assert len(post_statements) == 1
    for statement in (*get_statements, *post_statements):
        assert "JOIN full_domains" in statement
        assert "JOIN apex_domains" in statement
        assert "path_digest" in statement
        assert ".path =" in statement
    assert "JOIN content_type_codes" in post_statements[0]


def test_digest_collision_never_matches_or_reuses_a_different_full_path(
    request_identity_db,
    monkeypatch,
) -> None:
    db, _storage = request_identity_db
    forced_digest = UUID("00112233-4455-6677-8899-aabbccddeeff")
    monkeypatch.setattr(shared_storage, "path_digest", lambda _path: forced_digest)

    first = shared_storage.get_or_create_url(db, "https://example.com/first")
    db.commit()

    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://example.com/second",
        )
        is None
    )
    with pytest.raises(IntegrityError):
        shared_storage.get_or_create_url(db, "https://example.com/second")
    db.rollback()

    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://example.com/first",
        ).id
        == first.id
    )


def test_get_or_create_url_reuses_the_existing_identity_chain(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    target = "https://www.example.com/existing?page=1"

    url_row = shared_storage.get_or_create_url(db, target)
    full_domain = db.get(models.FullDomain, url_row.full_domain_id)
    apex_domain = db.get(models.ApexDomain, full_domain.apex_domain_id)
    db.commit()
    original_ids = (apex_domain.id, full_domain.id, url_row.id)

    existing = shared_storage.get_or_create_url(db, target)
    db.flush()
    existing_full_domain = db.get(models.FullDomain, existing.full_domain_id)
    existing_apex_domain = db.get(
        models.ApexDomain, existing_full_domain.apex_domain_id
    )

    assert (
        existing_apex_domain.id,
        existing_full_domain.id,
        existing.id,
    ) == original_ids
    assert shared_storage.find_get_url_by_identity(db, target).id == existing.id


def test_get_or_create_url_fails_closed_when_identity_has_no_state(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    target = "https://www.example.com/corrupt"
    url_row = shared_storage.get_or_create_url(db, target)
    db.commit()

    state = db.get(models.GetUrlState, url_row.id)
    assert state is not None
    db.delete(state)
    db.commit()

    with pytest.raises(RuntimeError, match="missing its 1:1 state row"):
        shared_storage.get_or_create_url(db, target)


def test_find_get_url_by_identity_keeps_non_default_ports_separate(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    default = shared_storage.get_or_create_url(db, "https://example.com/items")
    alternate = shared_storage.get_or_create_url(
        db,
        "https://example.com:8443/items",
    )

    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://example.com:443/items",
        ).id
        == default.id
    )
    assert (
        shared_storage.find_get_url_by_identity(
            db,
            "https://EXAMPLE.com:8443/items",
        ).id
        == alternate.id
    )


def test_find_get_url_by_identity_is_read_only_and_rejects_userinfo(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    models_to_count = (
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


def test_url_ingress_rejects_unsupported_transport_and_malformed_urls(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    with pytest.raises(ValueError, match="http or https"):
        shared_storage.get_or_create_url(db, "ftp://example.com/archive")
    with pytest.raises(ValueError, match="hostname"):
        shared_storage.get_or_create_url(db, "https:///archive")
    with pytest.raises(ValueError, match="port"):
        shared_storage.get_or_create_url(db, "https://example.com:99999/archive")
    with pytest.raises(ValueError, match="userinfo"):
        shared_storage.get_or_create_url(db, "https://user:secret@example.com/archive")
    with pytest.raises(ValueError, match="non-empty absolute URL"):
        shared_storage.get_or_create_url(db, "")
    with pytest.raises(ValueError, match="non-empty absolute URL"):
        shared_storage.get_or_create_url(db, " https://example.com/archive")
    with pytest.raises(ValueError, match="control characters"):
        shared_storage.get_or_create_url(db, "https://example.com/archive\n")
    with pytest.raises(ValueError, match="control characters"):
        shared_storage.get_or_create_url(db, "https://example.com/arch\tive")
    with pytest.raises(ValueError, match="http or https"):
        shared_storage.get_or_create_post_url(
            db,
            "ftp://example.com/archive",
            request_content_type="application/json",
        )
    with pytest.raises(ValueError, match="content type must not be empty"):
        shared_storage.get_or_create_post_url(
            db, "https://example.com/archive", request_content_type=""
        )

    assert db.query(models.ApexDomain).count() == 0
    assert db.query(models.FullDomain).count() == 0
    assert db.query(models.GetUrl).count() == 0
    assert db.query(models.PostUrl).count() == 0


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
