from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from sqlalchemy import Engine, event, inspect, text
from sqlalchemy.orm import Session

from aichiver.artifact_identity import (
    artifact_content_key,
    pack_artifact_content_key,
)
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture_identity import pack_capture_id
from aichiver.db.models import (
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    PostCapture,
    SiteAiPackage,
    SiteAiAuthoringPolicy,
)
from aichiver.archive.replay import capture_lookup
from aichiver.archive.replay.capture_lookup import selection as capture_selection
from aichiver.request_identity import NormalizedRequestIdentity
from aichiver.db.url_persistence import get_or_create_post_url, get_or_create_url
from aichiver.time import PROJECT_EPOCH_UTC, encode_project_second, unix_seconds


EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)


@pytest.fixture
def db(postgres_database_engine: Engine) -> Iterator[Session]:
    with Session(postgres_database_engine) as session:
        session.add_all(
            [
                SiteAiPackage(id=0),
                ContentTypeCode(id=1, name="application/octet-stream"),
            ]
        )
        session.commit()
        yield session


def _capture_id(second_offset: int, duration_tick: int = 1) -> int:
    instant = PROJECT_EPOCH_UTC + timedelta(seconds=second_offset)
    return pack_capture_id(encode_project_second(instant), 0, duration_tick)


def _artifact(db: Session, payload: bytes, *, offset: int) -> Artifact:
    file_row = db.get(ArtifactFile, 1)
    if file_row is None:
        file_row = ArtifactFile(id=1, written_bytes=1_000_000)
        db.add(file_row)
        db.flush()
    row = Artifact(
        id=pack_artifact_id(1, offset),
        content_key=artifact_content_key(payload),
    )
    db.add(row)
    db.flush()
    return row


def _get_capture(
    db: Session,
    url: str,
    *,
    second_offset: int,
    duration_tick: int,
    payload: bytes,
    http_status: int = 200,
) -> GetCapture:
    url_row = get_or_create_url(db, url)
    artifact = _artifact(db, payload, offset=second_offset * 100 + duration_tick)
    capture = GetCapture(
        id=_capture_id(second_offset, duration_tick),
        url_id=url_row.id,
        artifact_id=artifact.id,
        content_type_code=1,
        http_status=http_status,
    )
    db.add(capture)
    db.commit()
    return capture


def test_nearest_get_uses_second_distance_then_earlier_second(db: Session) -> None:
    newer = _get_capture(
        db,
        "https://example.com/page",
        second_offset=110,
        duration_tick=1,
        payload=b"newer",
    )
    _get_capture(
        db,
        "https://example.com/page",
        second_offset=90,
        duration_tick=1,
        payload=b"older-a",
    )
    older_probe_result = _get_capture(
        db,
        "https://example.com/page",
        second_offset=90,
        duration_tick=2,
        payload=b"older-b",
    )

    selected = capture_lookup.nearest_get_capture(
        db,
        "https://example.com/page",
        EPOCH_UNIX_SECOND + 100,
    )

    assert selected is not None
    assert selected.capture.id == older_probe_result.id
    assert selected.capture.id != newer.id
    assert selected.capture_second == EPOCH_UNIX_SECOND + 90
    assert selected.probe_candidate_count == 2


def test_nearest_get_handles_targets_outside_project_range(db: Session) -> None:
    first = _get_capture(
        db,
        "https://example.com/page",
        second_offset=100,
        duration_tick=1,
        payload=b"first",
        http_status=503,
    )
    last = _get_capture(
        db,
        "https://example.com/page",
        second_offset=200,
        duration_tick=1,
        payload=b"last",
    )

    before_epoch = capture_lookup.nearest_get_capture(db, "https://example.com/page", 1)
    after_horizon = capture_lookup.nearest_get_capture(
        db,
        "https://example.com/page",
        10**12,
    )

    assert before_epoch is not None and before_epoch.capture.id == first.id
    assert before_epoch.capture.http_status == 503
    assert before_epoch.probe_candidate_count == 1
    assert after_horizon is not None and after_horizon.capture.id == last.id
    assert after_horizon.probe_candidate_count == 1


def test_target_second_uses_right_probe_and_requires_no_same_second_id_contract(
    db: Session,
) -> None:
    first = _get_capture(
        db,
        "https://example.com/exact",
        second_offset=100,
        duration_tick=7,
        payload=b"first",
    )
    _get_capture(
        db,
        "https://example.com/exact",
        second_offset=100,
        duration_tick=9,
        payload=b"second",
    )

    selected = capture_lookup.nearest_get_capture(
        db,
        "https://example.com/exact",
        EPOCH_UNIX_SECOND + 100,
    )

    assert selected is not None
    assert selected.capture.id == first.id
    assert selected.capture_second == EPOCH_UNIX_SECOND + 100


def test_response_content_type_is_loaded_with_selected_graph(db: Session) -> None:
    content_type = ContentTypeCode(name='text/html; charset="utf-8"; boundary="source"; content-encoding:"gzip"')
    db.add(content_type)
    db.flush()
    capture = _get_capture(
        db,
        "https://example.com/framed",
        second_offset=100,
        duration_tick=1,
        payload=b"framed",
    )
    capture.content_type_code = content_type.id
    db.commit()

    selection = capture_lookup.nearest_get_capture(
        db,
        "https://example.com/framed",
        EPOCH_UNIX_SECOND + 100,
    )

    assert selection is not None
    assert selection.response_content_type == (
        'text/html; boundary="source"; charset="utf-8"'
    )
    assert selection.response_content_encoding == "gzip"


def test_dangling_nearest_capture_fails_closed_without_falling_back(db: Session) -> None:
    older = _get_capture(
        db,
        "https://example.com/page",
        second_offset=10,
        duration_tick=1,
        payload=b"older",
    )
    nearest = _get_capture(
        db,
        "https://example.com/page",
        second_offset=12,
        duration_tick=1,
        payload=b"nearest",
    )
    artifact = db.get(Artifact, nearest.artifact_id)
    assert artifact is not None
    db.delete(artifact)
    db.commit()

    with pytest.raises(capture_lookup.ReplayGraphError):
        capture_lookup.nearest_get_capture(
            db,
            "https://example.com/page",
            EPOCH_UNIX_SECOND + 12,
        )
    assert db.get(GetCapture, older.id) is not None


def test_graph_reads_current_packfile_boundary_despite_stale_identity_map(
    db: Session,
) -> None:
    capture = _get_capture(
        db,
        "https://example.com/stale-packfile",
        second_offset=12,
        duration_tick=1,
        payload=b"payload",
    )
    artifact_file = db.get(ArtifactFile, 1)
    assert artifact_file is not None
    assert artifact_file.written_bytes == 1_000_000
    db.connection().exec_driver_sql(
        "UPDATE artifact_files SET written_bytes = 0 WHERE id = 1"
    )
    assert artifact_file.written_bytes == 1_000_000

    with pytest.raises(capture_lookup.ReplayGraphError):
        capture_lookup.capture_selection(
            db,
            capture_kind="get",
            capture_id=int(capture.id),
        )


def test_graph_refreshes_stale_artifact_identity_before_validation(db: Session) -> None:
    capture = _get_capture(
        db,
        "https://example.com/stale-artifact",
        second_offset=12,
        duration_tick=1,
        payload=b"payload",
    )
    artifact = db.get(Artifact, capture.artifact_id)
    assert artifact is not None
    original_content_key = artifact.content_key
    oversized_content_key = pack_artifact_content_key(
        size_bytes=2_000_000,
        content_hash=b"\0" * 16,
    )
    db.connection().exec_driver_sql(
        "UPDATE artifacts SET content_key = %s WHERE id = %s",
        (oversized_content_key, int(artifact.id)),
    )
    assert artifact.content_key == original_content_key

    with pytest.raises(capture_lookup.ReplayGraphError):
        capture_lookup.capture_selection(
            db,
            capture_kind="get",
            capture_id=int(capture.id),
        )
    assert artifact.content_key == oversized_content_key
    assert artifact.size_bytes == 2_000_000


def test_graph_rejects_redundant_final_url_override(db: Session) -> None:
    capture = _get_capture(
        db,
        "https://example.com/redundant",
        second_offset=12,
        duration_tick=1,
        payload=b"payload",
    )
    capture.final_url_override = "https://example.com/redundant"
    db.commit()

    with pytest.raises(capture_lookup.ReplayGraphError):
        capture_lookup.capture_selection(
            db,
            capture_kind="get",
            capture_id=int(capture.id),
        )


def test_domain_capture_page_filters_before_loading_complete_graph(db: Session) -> None:
    expected = _get_capture(
        db,
        "https://example.com/domain-page",
        second_offset=12,
        duration_tick=1,
        payload=b"expected",
    )
    _get_capture(
        db,
        "https://other.example.net/domain-page",
        second_offset=13,
        duration_tick=1,
        payload=b"other",
    )
    url_row = capture_lookup.get_url_rows(db, "https://example.com/domain-page")[0]
    full_domain = db.get(FullDomain, url_row.full_domain_id)
    assert full_domain is not None

    capture_ids = capture_lookup.domain_capture_ids(
        db,
        capture_kind="get",
        apex_domain_id=int(full_domain.apex_domain_id),
        max_capture_id=None,
        limit=2,
    )

    assert capture_ids == [expected.id]
    selections = capture_lookup.capture_selections(db, capture_kind="get", capture_ids=capture_ids)
    assert selections[0].original_url == "https://example.com/domain-page"


def test_equivalent_idna_and_unicode_inputs_share_one_identity(db: Session) -> None:
    first = _get_capture(
        db,
        "https://xn--bcher-kva.example/%C3%BCber",
        second_offset=10,
        duration_tick=1,
        payload=b"ascii",
    )
    second = _get_capture(
        db,
        "https://bücher.example/über",
        second_offset=20,
        duration_tick=1,
        payload=b"unicode",
    )

    for url, target, expected in (
        ("https://bücher.example/über", EPOCH_UNIX_SECOND + 19, second),
        ("https://xn--bcher-kva.example/%C3%BCber", EPOCH_UNIX_SECOND + 11, first),
    ):
        selected = capture_lookup.nearest_get_capture(db, url, target)
        assert selected is not None and selected.capture.id == expected.id


def test_post_lookup_requires_exact_content_type_and_request_content_key(
    db: Session,
) -> None:
    body = b'{"query":"alpha"}'
    response = b'{"result":1}'
    request_artifact = _artifact(db, body, offset=100)
    response_artifact = _artifact(db, response, offset=200)
    post_url = get_or_create_post_url(
        db,
        "https://example.com/search",
        request_content_type="application/json",
    )
    capture = PostCapture(
        id=_capture_id(100, 1),
        url_id=post_url.id,
        request_artifact_id=request_artifact.id,
        response_artifact_id=response_artifact.id,
        content_type_code=1,
        http_status=201,
    )
    db.add(capture)
    db.commit()
    storage = type(
        "Storage",
        (),
        {
            "get_bytes": lambda _self, artifact_id, size_bytes: {
                request_artifact.id: body,
                response_artifact.id: response,
            }[artifact_id]
        },
    )()
    selected = capture_lookup.nearest_post_capture(
        db,
        "https://example.com/search",
        NormalizedRequestIdentity("application/json", body),
        EPOCH_UNIX_SECOND + 100,
    )
    wrong_bytes = capture_lookup.nearest_post_capture(
        db,
        "https://example.com/search",
        NormalizedRequestIdentity("application/json", b'{"query":"beta"}'),
        EPOCH_UNIX_SECOND + 100,
    )
    wrong_type = capture_lookup.nearest_post_capture(
        db,
        "https://example.com/search",
        NormalizedRequestIdentity("text/plain", body),
        EPOCH_UNIX_SECOND + 100,
    )

    assert selected is not None
    assert selected.kind == "post"
    assert selected.capture.id == capture.id
    assert selected.request_artifact == request_artifact
    assert capture_lookup.read_selection_bytes(selected, storage=storage) == response
    assert wrong_bytes is None
    assert wrong_type is None


def test_request_content_key_lookup_does_not_read_packfile(
    db: Session,
) -> None:
    body = b"expected"
    artifact = _artifact(db, body, offset=100)

    from aichiver.archive.replay.capture_lookup.queries import _exact_request_artifact

    assert _exact_request_artifact(db, body) == artifact


@contextmanager
def _captured_sql(engine: Engine) -> Iterator[list[tuple[str, object]]]:
    statements: list[tuple[str, object]] = []

    def before_execute(_conn, _cursor, statement, parameters, _context, _many):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)


def test_get_nearest_is_one_two_probe_sql_round_trip_with_replay_index(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture = _get_capture(
        db,
        "https://example.com/probe",
        second_offset=100,
        duration_tick=1,
        payload=b"probe",
    )
    url_row = capture_lookup.get_url_rows(db, "https://example.com/probe")[0]
    monkeypatch.setattr(
        capture_selection,
        "find_get_url_by_identity",
        lambda *_args: url_row,
    )
    db.execute(text("SET LOCAL enable_seqscan = off"))

    with _captured_sql(db.get_bind()) as statements:
        selected = capture_lookup.nearest_get_capture(
            db,
            "https://example.com/probe",
            EPOCH_UNIX_SECOND + 100,
        )

    assert selected is not None and selected.capture.id == capture.id
    assert len(statements) == 1
    sql, parameters = statements[0]
    normalized = " ".join(sql.lower().split())
    assert "union all" in normalized
    assert normalized.count(" limit ") == 2
    assert "count(" not in normalized
    assert "notes_json" not in normalized
    assert "proxy_url" not in normalized
    plan = db.connection().exec_driver_sql(
        f"EXPLAIN (COSTS OFF) {sql}",
        parameters,
    ).scalars().all()
    assert "ix_get_captures_url_id" in "\n".join(plan)


@pytest.mark.parametrize("kind", ["get", "post"])
def test_latest_capture_loads_request_specific_graph_in_one_query(db: Session, kind: str):
    request = _artifact(db, b"request", offset=10)
    other_request = _artifact(db, b"other request", offset=20)
    response = _artifact(db, b"response", offset=40)
    address = "https://example.com/latest"
    if kind == "get":
        url = get_or_create_url(db, address)
        other_url = get_or_create_url(db, address + "/other")
    else:
        url = get_or_create_post_url(db, address, request_content_type="text/plain")
        other_url = url
    url_id, request_id = url.id, request.id
    for second in (100, 200, 300):
        fields = dict(
            id=_capture_id(second), url_id=other_url.id if second == 300 else url_id,
            content_type_code=1, http_status=201,
        )
        if kind == "get":
            capture = GetCapture(**fields, artifact_id=response.id)
        else:
            capture = PostCapture(
                **fields, response_artifact_id=response.id,
                request_artifact_id=other_request.id if second == 300 else request_id,
            )
        db.add(capture)
    db.commit()

    with _captured_sql(db.get_bind()) as statements:
        selected = capture_lookup.latest_capture_selection(
            db, capture_kind=kind, url_id=url_id,
            request_artifact_id=request_id if kind == "post" else None,
        )

    assert selected is not None and selected.capture.id == _capture_id(200)
    assert selected.original_url == address
    assert selected.response_content_type == "application/octet-stream"
    assert selected.capture.http_status == 201
    assert len(statements) == 1


def test_post_nearest_has_request_url_id_indexable_shape(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b"request"
    request_artifact = _artifact(db, body, offset=10)
    response_artifact = _artifact(db, b"response", offset=20)
    post_url = get_or_create_post_url(
        db,
        "https://example.com/post-probe",
        request_content_type="application/octet-stream",
    )
    capture = PostCapture(
        id=_capture_id(100, 1),
        url_id=post_url.id,
        request_artifact_id=request_artifact.id,
        response_artifact_id=response_artifact.id,
        content_type_code=1,
        http_status=200,
    )
    db.add(capture)
    db.commit()
    # Materialize these identities before statement counting; the replay call
    # itself must issue only the combined candidate/graph statement.
    _ = int(post_url.id), int(request_artifact.id)
    monkeypatch.setattr(
        capture_selection,
        "find_post_url_by_identity",
        lambda *_args: post_url,
    )
    monkeypatch.setattr(
        capture_selection,
        "_exact_request_artifact",
        lambda *_args: request_artifact,
    )
    with _captured_sql(db.get_bind()) as statements:
        selected = capture_lookup.nearest_post_capture(
            db,
            "https://example.com/post-probe",
            NormalizedRequestIdentity("application/octet-stream", body),
            EPOCH_UNIX_SECOND + 100,
        )

    assert selected is not None and selected.capture.id == capture.id
    assert len(statements) == 1
    sql = statements[0][0]
    normalized = " ".join(sql.lower().split())
    assert "union all" in normalized
    assert normalized.count(" limit ") == 2
    assert "count(" not in normalized
    assert normalized.count("post_captures.request_artifact_id =") == 2
    assert normalized.count("post_captures.url_id =") == 2
    assert normalized.count("post_captures.id <") == 1
    assert normalized.count("post_captures.id >=") == 1
    assert normalized.count("order by post_captures.id desc") == 1
    assert normalized.count("order by post_captures.id asc") >= 1

    indexes = {
        str(index["name"]): index
        for index in inspect(db.get_bind()).get_indexes("post_captures")
    }
    assert indexes["ix_post_captures_request_artifact_url"]["column_names"] == [
        "request_artifact_id",
        "url_id",
        "id",
    ]


def test_package_render_reads_graph_and_route_once_before_releasing_transaction(db, monkeypatch):
    from fastapi import Request
    from site_package_sdk import RenderResult
    from aichiver.api import package_render
    from aichiver.config import Settings

    url = "https://example.com/render-boundary"
    capture = _get_capture(
        db, url, second_offset=900, duration_tick=1, payload=b"body",
    )
    capture_id = str(capture.id)
    db.rollback()
    settings = Settings(
        _env_file=None, app_origin="http://app.example",
        replay_origin="http://replay.example", package_render_origin="http://render.example",
    )
    monkeypatch.setattr(package_render, "get_settings", lambda: settings)
    request = Request({
        "type": "http", "scheme": "http", "server": ("render.example", 80),
        "headers": [(b"host", b"render.example")], "path": "/", "query_string": b"",
    })

    class Runtime:
        def call(self, package_id, entry, function, kwargs, **options):
            assert package_id == 0
            assert not db.in_transaction()
            return RenderResult.html("rendered")

    with _captured_sql(db.get_bind()) as statements:
        response = package_render.render_package_capture(
            "get", capture_id, request, url=url, db=db, runtime=Runtime(),
        )
    assert response.body == b"rendered"
    assert len(statements) == 2  # one complete graph and one current route
    assert not db.in_transaction()


@pytest.mark.parametrize("bad_kind,bad_second", [("get", 19), ("post", 19), ("post", 20)])
def test_domain_page_defers_corrupt_graph_until_it_is_visible(db: Session, bad_kind: str, bad_second: int) -> None:
    from aichiver.application.domains.service import domain_capture_page

    address = "https://example.com/domain-lookahead"
    visible = _get_capture(db, address, second_offset=20, duration_tick=1, payload=b"visible")
    if bad_kind == "get":
        bad = _get_capture(db, address, second_offset=19, duration_tick=1, payload=b"bad")
        bad.artifact_id = 999
    else:
        post = get_or_create_post_url(db, address, request_content_type="text/plain")
        bad = PostCapture(
            id=_capture_id(bad_second), url_id=post.id, request_artifact_id=999,
            response_artifact_id=999, content_type_code=1, http_status=200,
        )
        db.add(bad)
    db.add(SiteAiAuthoringPolicy(
        id=1, success_weight=5, failure_weight=1, thresholds="50,200,500", global_notes_auto=True,
    ))
    db.commit()
    url = capture_lookup.get_url_rows(db, address)[0]
    apex_id = db.get(FullDomain, url.full_domain_id).apex_domain_id

    page = domain_capture_page(db, apex_domain_id=apex_id, positions={}, limit=1)
    assert [entry.capture_id for entry in page.entries] == [visible.id]
    assert page.has_more is True
    with pytest.raises(capture_lookup.ReplayGraphError):
        domain_capture_page(db, apex_domain_id=apex_id, positions=page.next_positions, limit=1)
