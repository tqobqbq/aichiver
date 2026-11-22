from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from site_package_sdk import FetchRequest

import aichiver.db.models as models
import aichiver.url_identity as url_identity_module
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.artifact_locator import pack_artifact_id
from aichiver.db import url_persistence
from aichiver.db.codebooks import content_type_code
from aichiver.http_content_type import normalize_content_type_header
from aichiver.request_identity import MULTIPART_BOUNDARY, normalize_request_identity
from aichiver.url_identity import reconstruct_persisted_url


def _request_type(value: str) -> str:
    return normalize_request_identity(value, b"").content_type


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

            def with_for_update(self):
                self.actual = self.actual.with_for_update()
                return self

            def one_or_none(self):
                nonlocal hidden
                if not hidden:
                    hidden = True
                    return None
                return self.actual.one_or_none()

        return HiddenOnceQuery()

    monkeypatch.setattr(db, "query", query)


def _hide_first_batch_read(monkeypatch, name: str) -> None:
    """Make one batched identity pre-read miss so the insert must recover."""

    original = getattr(url_persistence, name)
    hidden = False

    def read(db, keys):
        nonlocal hidden
        if hidden:
            return original(db, keys)
        hidden = True
        return {}

    monkeypatch.setattr(url_persistence, name, read)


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
        self.reads: list[int] = []
        self.payloads: dict[int, bytes] = {}

    def put_bytes(self, data: bytes, *, db):
        _ = db
        self.writes.append(data)
        offset = len(self.writes) * 100
        self.payloads[pack_artifact_id(1, offset)] = data
        return pack_artifact_id(1, offset)

    def get_bytes(self, key: int, size_bytes: int) -> bytes:
        self.reads.append(key)
        try:
            return self.payloads[key]
        except KeyError as exc:
            raise FileNotFoundError(key) from exc


@pytest.fixture
def request_identity_db(postgres_database_engine: Engine):
    storage = _PackStorage()
    with Session(postgres_database_engine) as db:
        db.add(models.SiteAiPackage(id=0))
        db.flush()
        db.add(models.ArtifactFile(id=1, written_bytes=0))
        db.commit()
        yield db, storage


def test_request_artifacts_are_content_addressed_independently_of_post_content_type(
    request_identity_db,
) -> None:
    db, storage = request_identity_db
    payload = b'{"page": 1}'

    first = store_artifact(db, payload, storage=storage)
    same = store_artifact(db, payload, storage=storage)
    other = store_artifact(db, b'{"page": 2}', storage=storage)
    empty = store_artifact(db, b"", storage=storage)
    json_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type=_request_type("Application/JSON"),
    )
    text_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type=_request_type("text/plain"),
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


def test_post_capture_rejects_invalid_content_type_before_persistence(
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
            request = FetchRequest(
                url="https://example.com/items", method="POST", content_type=value,
            )
            identity = normalize_request_identity(request.content_type, request.body)
            url_persistence.get_or_create_post_url(
                db,
                request.url,
                request_content_type=identity.content_type,
            )

    assert storage.writes == []
    assert db.query(models.Artifact).count() == 0
    assert db.query(models.ContentTypeCode).count() == 0


def test_get_or_create_helpers_recover_from_concurrent_unique_conflicts(
    request_identity_db,
    monkeypatch,
) -> None:
    db, storage = request_identity_db
    payload = b'{"page": 1}'

    artifact = store_artifact(db, payload, storage=storage)
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.Artifact)
        assert (
            store_artifact(db, payload, storage=storage).id
            == artifact.id
        )
    assert storage.writes == [payload]
    assert storage.reads == []

    get_url = url_persistence.get_or_create_url(db, "https://example.com/items")
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_batch_read(scoped, "_select_get_urls")
        recovered_get_url = url_persistence.get_or_create_url(
            db, "https://example.com/items"
        )
    assert recovered_get_url.id == get_url.id
    assert (
        db.query(models.GetUrlState)
        .filter(models.GetUrlState.url_id == get_url.id)
        .count()
        == 1
    )

    post_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items",
        request_content_type=_request_type("application/json"),
    )
    db.commit()
    with monkeypatch.context() as scoped:
        _hide_first_query_result(scoped, db, models.PostUrl)
        recovered_post_url = url_persistence.get_or_create_post_url(
            db,
            "https://example.com/items",
            request_content_type=_request_type("application/json"),
        )
    assert recovered_post_url.id == post_url.id


def test_concurrent_get_identity_creates_exactly_one_url_state_chain(
    postgres_session_factory,
) -> None:
    target = "https://race.example.com/items?page=1"
    workers = 8
    start = Barrier(workers)

    with postgres_session_factory.begin() as db:
        db.add(models.SiteAiPackage(id=0))

    def create() -> int:
        with postgres_session_factory() as db:
            start.wait(timeout=10)
            row = url_persistence.get_or_create_url(db, target)
            row_id = int(row.id)
            db.commit()
            return row_id

    with ThreadPoolExecutor(max_workers=workers) as pool:
        row_ids = tuple(pool.map(lambda _index: create(), range(workers)))

    assert len(set(row_ids)) == 1
    with postgres_session_factory() as db:
        assert db.query(models.ApexDomain).count() == 1
        assert db.query(models.FullDomain).count() == 1
        assert db.query(models.GetUrl).count() == 1
        assert db.query(models.GetUrlState).count() == 1


def _full_domain(db: Session, url: str) -> models.FullDomain:
    return url_persistence.get_or_create_full_domains(
        db, (url_persistence.url_identity(url),)
    )[0]


def test_root_and_subdomain_full_domain_identity_is_unique_and_race_safe(
    request_identity_db,
    monkeypatch,
) -> None:
    db, _storage = request_identity_db

    root = _full_domain(db, "https://example.com/")
    subdomain = _full_domain(db, "https://www.example.com/")
    db.commit()
    root_id = root.id
    apex_domain_id = root.apex_domain_id

    with monkeypatch.context() as scoped:
        _hide_first_batch_read(scoped, "_select_full_domains")
        recovered_root = _full_domain(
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

    first_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type=_request_type(f"{media_type}; boundary=AaB03X"),
    )
    random_boundary_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/upload",
        request_content_type=_request_type(f"{media_type}; boundary=OtherBoundary"),
    )

    assert random_boundary_url.id == first_url.id
    first_code = db.get(models.ContentTypeCode, first_url.request_content_type_code)
    assert first_code.name == f"{media_type}; boundary"
    assert "AaB03X" not in first_code.name
    assert "OtherBoundary" not in first_code.name
    assert MULTIPART_BOUNDARY not in first_code.name
    assert storage.writes == []


def test_response_content_type_codebook_accepts_normalized_values_longer_than_request_limit(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    response_content_type = "text/plain; profile=" + ("x" * 300)

    code_id = content_type_code(db, normalize_content_type_header(response_content_type))
    db.flush()

    stored_name = db.get(models.ContentTypeCode, code_id).name
    assert stored_name == normalize_content_type_header(response_content_type)
    assert len(stored_name) > 255


def test_get_and_post_url_identity_is_unique_at_the_database_level(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    get_url = url_persistence.get_or_create_url(db, "https://example.com/items?page=1")
    same_get_url = url_persistence.get_or_create_url(
        db, "https://example.com/items?page=1"
    )
    post_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type=_request_type("application/json"),
    )
    same_post_url = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type=_request_type(" Application/JSON "),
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

    get_url = url_persistence.get_or_create_url(db, unicode_url)
    same_get_url = url_persistence.get_or_create_url(db, canonical_url)
    post_url = url_persistence.get_or_create_post_url(
        db,
        unicode_url,
        request_content_type=_request_type("application/json"),
    )

    assert get_url.id == same_get_url.id
    assert _reconstructed_url(db, get_url) == canonical_url
    assert _reconstructed_url(db, post_url) == canonical_url


def test_url_identity_distinguishes_non_default_ports_and_post_content_types(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    implicit_https = url_persistence.get_or_create_url(
        db, "https://example.com/items?page=1"
    )
    explicit_https_default = url_persistence.get_or_create_url(
        db, "https://example.com:443/items?page=1"
    )
    alternate_https = url_persistence.get_or_create_url(
        db, "https://example.com:8443/items?page=1"
    )
    other_https_port = url_persistence.get_or_create_url(
        db, "https://example.com:9443/items?page=1"
    )
    implicit_http = url_persistence.get_or_create_url(
        db, "http://example.com/items?page=1"
    )
    explicit_http_default = url_persistence.get_or_create_url(
        db, "http://example.com:80/items?page=1"
    )
    alternate_http = url_persistence.get_or_create_url(
        db, "http://example.com:8080/items?page=1"
    )

    json_post = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type=_request_type("application/json"),
    )
    explicit_default_json_post = url_persistence.get_or_create_post_url(
        db,
        "https://example.com:443/items?page=1",
        request_content_type=_request_type("application/json"),
    )
    form_post = url_persistence.get_or_create_post_url(
        db,
        "https://example.com/items?page=1",
        request_content_type=_request_type("application/x-www-form-urlencoded"),
    )
    alternate_port_json_post = url_persistence.get_or_create_post_url(
        db,
        "https://example.com:8443/items?page=1",
        request_content_type=_request_type("application/json"),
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

    implicit = url_persistence.get_or_create_url(
        db,
        "https://example.com/implicit?page=1",
    )
    explicit_default = url_persistence.get_or_create_url(
        db,
        "https://example.com:443/explicit?page=1",
    )

    assert (
        url_persistence.find_get_url_by_identity(
            db,
            "https://EXAMPLE.com:443/implicit?page=1",
        ).id
        == implicit.id
    )
    assert (
        url_persistence.find_get_url_by_identity(
            db,
            "https://example.com/explicit?page=1",
        ).id
        == explicit_default.id
    )


def test_get_and_post_identity_lookups_are_one_join_and_verify_the_full_path(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    get_url = url_persistence.get_or_create_url(
        db,
        "https://www.example.com:8443/items?b=2&a=1",
    )
    post_url = url_persistence.get_or_create_post_url(
        db,
        "https://www.example.com:8443/items?b=2&a=1",
        request_content_type=_request_type("application/json"),
    )
    db.commit()

    statements: list[tuple[str, object]] = []

    def record_statement(_connection, _cursor, statement, parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append((statement, parameters))

    engine = db.get_bind()
    db.connection().exec_driver_sql("SET LOCAL enable_seqscan = off")
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        found_get = url_persistence.find_get_url_by_identity(
            db,
            "https://WWW.EXAMPLE.COM:8443/items?b=2&a=1",
        )
        get_statements = list(statements)
        statements.clear()
        found_post = url_persistence.find_post_url_by_identity(
            db,
            "https://www.example.com:8443/items?b=2&a=1",
            _request_type("Application/JSON"),
        )
        post_statements = list(statements)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    assert found_get is not None and found_get.id == get_url.id
    assert found_post is not None and found_post.id == post_url.id
    assert len(get_statements) == 1
    assert len(post_statements) == 1
    for statement, _parameters in (*get_statements, *post_statements):
        assert "JOIN full_domains" in statement
        assert "JOIN apex_domains" in statement
        assert ".path_digest =" in statement
        assert ".path =" in statement
    assert "JOIN content_type_codes" in post_statements[0][0]

    get_sql, get_parameters = get_statements[0]
    get_plan = "\n".join(
        db.connection()
        .exec_driver_sql(f"EXPLAIN (COSTS OFF) {get_sql}", get_parameters)
        .scalars()
        .all()
    )
    assert "uq_get_urls_identity" in get_plan
    assert "Seq Scan on get_urls" not in get_plan

    post_sql, post_parameters = post_statements[0]
    post_plan = "\n".join(
        db.connection()
        .exec_driver_sql(f"EXPLAIN (COSTS OFF) {post_sql}", post_parameters)
        .scalars()
        .all()
    )
    assert "uq_post_urls_identity" in post_plan
    assert "Seq Scan on post_urls" not in post_plan


def test_digest_match_still_requires_the_exact_full_path(
    request_identity_db,
    monkeypatch,
) -> None:
    db, _storage = request_identity_db
    first = url_persistence.get_or_create_url(db, "https://example.com/first")
    db.commit()
    first_digest = url_identity_module.path_digest("/first")
    monkeypatch.setattr(url_identity_module, "path_digest", lambda _path: first_digest)

    assert (
        url_persistence.find_get_url_by_identity(
            db,
            "https://example.com/second",
        )
        is None
    )
    assert (
        url_persistence.find_get_url_by_identity(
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

    url_row = url_persistence.get_or_create_url(db, target)
    full_domain = db.get(models.FullDomain, url_row.full_domain_id)
    apex_domain = db.get(models.ApexDomain, full_domain.apex_domain_id)
    db.commit()
    original_ids = (apex_domain.id, full_domain.id, url_row.id)

    existing = url_persistence.get_or_create_url(db, target)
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
    assert url_persistence.find_get_url_by_identity(db, target).id == existing.id


def test_get_or_create_url_fails_closed_when_identity_has_no_state(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db
    target = "https://www.example.com/corrupt"
    url_row = url_persistence.get_or_create_url(db, target)
    db.commit()

    state = db.get(models.GetUrlState, url_row.id)
    assert state is not None
    db.delete(state)
    db.commit()

    with pytest.raises(RuntimeError, match="missing its 1:1 state row"):
        url_persistence.get_or_create_url(db, target)


def test_find_get_url_by_identity_keeps_non_default_ports_separate(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    default = url_persistence.get_or_create_url(db, "https://example.com/items")
    alternate = url_persistence.get_or_create_url(
        db,
        "https://example.com:8443/items",
    )

    assert (
        url_persistence.find_get_url_by_identity(
            db,
            "https://example.com:443/items",
        ).id
        == default.id
    )
    assert (
        url_persistence.find_get_url_by_identity(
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
        url_persistence.find_get_url_by_identity(
            db,
            "https://missing.example.net:443/not-stored",
        )
        is None
    )
    with pytest.raises(ValueError, match="userinfo"):
        url_persistence.find_get_url_by_identity(
            db,
            "https://user:secret@example.com/private",
        )

    assert {model: db.query(model).count() for model in models_to_count} == before


def test_url_ingress_rejects_unsupported_transport_and_malformed_urls(
    request_identity_db,
) -> None:
    db, _storage = request_identity_db

    with pytest.raises(ValueError, match="http or https"):
        url_persistence.get_or_create_url(db, "ftp://example.com/archive")
    with pytest.raises(ValueError, match="hostname"):
        url_persistence.get_or_create_url(db, "https:///archive")
    with pytest.raises(ValueError, match="port"):
        url_persistence.get_or_create_url(db, "https://example.com:99999/archive")
    with pytest.raises(ValueError, match="userinfo"):
        url_persistence.get_or_create_url(db, "https://user:secret@example.com/archive")
    with pytest.raises(ValueError, match="non-empty absolute URL"):
        url_persistence.get_or_create_url(db, "")
    with pytest.raises(ValueError, match="non-empty absolute URL"):
        url_persistence.get_or_create_url(db, " https://example.com/archive")
    with pytest.raises(ValueError, match="control characters"):
        url_persistence.get_or_create_url(db, "https://example.com/archive\n")
    with pytest.raises(ValueError, match="control characters"):
        url_persistence.get_or_create_url(db, "https://example.com/arch\tive")
    with pytest.raises(ValueError, match="http or https"):
        url_persistence.get_or_create_post_url(
            db,
            "ftp://example.com/archive",
            request_content_type=_request_type("application/json"),
        )
    with pytest.raises(ValueError, match="content type must not be empty"):
        url_persistence.get_or_create_post_url(
            db, "https://example.com/archive", request_content_type=_request_type("")
        )

    assert db.query(models.ApexDomain).count() == 0
    assert db.query(models.FullDomain).count() == 0
    assert db.query(models.GetUrl).count() == 0
    assert db.query(models.PostUrl).count() == 0
