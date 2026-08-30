from __future__ import annotations

from datetime import UTC, datetime

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import FetchedResponse

from aichiver.db.models import (
    Artifact,
    ArtifactFile,
    ApexDomain,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    PostCapture,
    PostUrl,
    SiteAiPackage,
)

from aichiver.request_identity import (
    normalize_http_body_identity,
    normalize_request_identity,
    render_http_content_type,
)

from aichiver.settings import ExecutionSettings, Settings

from aichiver.site_ai.runtime.context.archive import DirectArchive

import aichiver.site_ai.runtime.context.archive as direct_archive_module

from aichiver.storage.factory import build_artifact_storage

from aichiver.storage.shared import find_get_url_by_identity


class _UnusedArchiveHttp:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, *_args, **_kwargs):
        self.calls.append("get")
        raise AssertionError("invalid archive input reached HTTP GET")

    def post(self, *_args, **_kwargs):
        self.calls.append("post")
        raise AssertionError("invalid archive input reached HTTP POST")


@pytest.fixture()
def postgres_direct_archive(
    postgres_session: Session,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> DirectArchive:
    settings = Settings(
        _env_file=None,
        local_artifact_root=str(tmp_path / "artifacts"),
    )
    monkeypatch.setattr(
        direct_archive_module,
        "execution_settings",
        lambda: ExecutionSettings.from_settings(settings),
    )
    monkeypatch.setattr(
        "aichiver.storage.factory.get_settings",
        lambda: settings,
    )
    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.flush()
    return DirectArchive(postgres_session, http=_UnusedArchiveHttp())


def test_direct_archive_postgresql_get_graph_summary_and_transient_metadata(
    postgres_session: Session,
    postgres_direct_archive: DirectArchive,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moments = iter(
        (
            datetime(2026, 8, 17, 12, 0, 2, tzinfo=UTC),
            datetime(2026, 8, 17, 12, 0, 1, tzinfo=UTC),
        )
    )

    class _ArchiveClock:
        @classmethod
        def now(cls, timezone):
            assert timezone is UTC
            return next(moments)

    monkeypatch.setattr(direct_archive_module, "datetime", _ArchiveClock)
    durable = {
        "requested_url": "https://archive.example/article",
        "request_method": "GET",
        "request_body": None,
        "request_content_type": None,
        "body": b"postprocessed representation",
        "status_code": 206,
        "content_type": "text/plain; charset=UTF-8",
        "final_url": "https://cdn.archive.example/final",
    }
    first = postgres_direct_archive.store_response(
        FetchedResponse(
            **durable,
            headers={"X-Transient": "header-marker-one"},
            cookies=({"name": "cookie-marker-one", "value": "one"},),
        )
    )
    second = postgres_direct_archive.store_response(
        FetchedResponse(
            **durable,
            headers={"X-Transient": "header-marker-two"},
            cookies=({"name": "cookie-marker-two", "value": "two"},),
        )
    )

    assert first.kind == second.kind == "get"
    assert first.id > second.id
    captures = postgres_session.scalars(
        sa.select(GetCapture).order_by(GetCapture.id)
    ).all()
    assert len(captures) == 2
    assert {
        (
            row.artifact_id,
            row.url_id,
            row.content_type_code,
            row.http_status,
            row.final_url_override,
        )
        for row in captures
    } == {
        (
            captures[0].artifact_id,
            captures[0].url_id,
            captures[0].content_type_code,
            206,
            "https://cdn.archive.example/final",
        )
    }
    assert postgres_session.scalar(sa.select(sa.func.count(Artifact.id))) == 1

    url_row = find_get_url_by_identity(
        postgres_session,
        "https://archive.example/article",
    )
    assert url_row is not None
    state = postgres_session.get(GetUrlState, int(url_row.id))
    assert state is not None
    assert max(capture.id for capture in captures) == first.id
    assert state.last_http_status is None

    replayed = postgres_direct_archive.read(
        url="https://archive.example/article",
        capture=second,
    )
    assert replayed.body == durable["body"]
    assert replayed.status_code == 206
    assert replayed.final_url == "https://cdn.archive.example/final"
    assert not hasattr(replayed, "headers")
    assert not hasattr(replayed, "cookies")
    assert "headers" not in GetCapture.__table__.c
    assert "cookies" not in GetCapture.__table__.c


def test_direct_archive_postgresql_post_multipart_graph_and_replay(
    postgres_session: Session,
    postgres_direct_archive: DirectArchive,
) -> None:
    request_boundary = "source-request-boundary"
    response_boundary = "source-response-boundary"
    request_body = (
        b"--source-request-boundary\r\n"
        b'Content-Disposition: form-data; name="query"\r\n\r\n'
        b"site ai\r\n"
        b"--source-request-boundary--\r\n"
    )
    response_body = (
        b"--source-response-boundary\r\n"
        b"Content-Type: text/plain\r\n\r\n"
        b"normalized response\r\n"
        b"--source-response-boundary--\r\n"
    )
    response = FetchedResponse(
        requested_url="https://forms.example/search",
        request_method="POST",
        request_body=request_body,
        request_content_type=(f"multipart/form-data; boundary={request_boundary}"),
        body=response_body,
        status_code=201,
        content_type=f"multipart/mixed; boundary={response_boundary}",
        final_url="https://forms.example/results",
        headers={"X-Transient": "response-header-marker"},
        cookies=({"name": "response-cookie-marker", "value": "ignored"},),
    )
    expected_request = normalize_request_identity(
        response.request_content_type or "application/octet-stream",
        request_body,
        fixed_boundary=(
            direct_archive_module.execution_settings().multipart_boundary
        ),
    )
    expected_response = normalize_http_body_identity(
        response.content_type or "application/octet-stream",
        response_body,
        fixed_boundary=(
            direct_archive_module.execution_settings().multipart_boundary
        ),
    )

    capture = postgres_direct_archive.store_response(response)

    assert capture.kind == "post"
    row = postgres_session.get(PostCapture, capture.id)
    assert row is not None
    assert row.http_status == 201
    assert row.final_url_override == "https://forms.example/results"
    assert row.request_artifact_id != row.response_artifact_id
    assert postgres_session.scalar(sa.select(sa.func.count(PostUrl.id))) == 1
    assert postgres_session.scalar(sa.select(sa.func.count(GetUrlState.url_id))) == 0

    selection = direct_archive_module.capture_lookup.capture_selection(
        postgres_session,
        capture_kind="post",
        capture_id=capture.id,
    )
    assert selection is not None
    assert selection.request_artifact is not None
    assert selection.request_content_type == expected_request.content_type
    storage = build_artifact_storage()
    assert (
        storage.get_bytes(selection.request_artifact.storage_path)
        == expected_request.body
    )
    assert storage.get_bytes(selection.artifact.storage_path) == expected_response.body

    replayed = postgres_direct_archive.read(
        url="https://forms.example/search",
        capture=capture,
    )
    assert replayed.body == expected_response.body
    assert replayed.content_type == render_http_content_type(
        expected_response.content_type,
        fixed_boundary=(
            direct_archive_module.execution_settings().multipart_boundary
        ),
    )
    assert replayed.status_code == 201
    assert replayed.final_url == "https://forms.example/results"
    assert "headers" not in PostCapture.__table__.c
    assert "cookies" not in PostCapture.__table__.c


def test_direct_archive_postgresql_late_failure_rolls_back_entire_savepoint(
    postgres_session: Session,
    postgres_direct_archive: DirectArchive,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_graph_proof(*_args, **_kwargs) -> bool:
        raise RuntimeError("forced graph proof failure")

    monkeypatch.setattr(
        direct_archive_module,
        "capture_write_is_persisted",
        fail_graph_proof,
    )
    response = FetchedResponse(
        requested_url="https://rollback.example/article",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=b"must not have a durable graph",
        status_code=200,
        content_type="text/html",
        final_url="https://rollback.example/article",
    )

    with pytest.raises(RuntimeError, match="forced graph proof failure"):
        postgres_direct_archive.store_response(response)

    for model in (
        ApexDomain,
        FullDomain,
        GetUrl,
        GetUrlState,
        ArtifactFile,
        Artifact,
        GetCapture,
        ContentTypeCode,
    ):
        assert (
            postgres_session.scalar(sa.select(sa.func.count()).select_from(model)) == 0
        )
    postgres_session.add(
        SiteAiPackage(id=1, is_active=True, current_commit_oid="package-1-commit")
    )
    postgres_session.flush()
    assert postgres_session.get(SiteAiPackage, 1) is not None


def test_direct_archive_postgresql_store_response_follows_root_rollback(
    postgres_session_factory: sessionmaker[Session],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        _env_file=None,
        local_artifact_root=str(tmp_path / "artifacts"),
    )
    monkeypatch.setattr(
        direct_archive_module,
        "execution_settings",
        lambda: ExecutionSettings.from_settings(settings),
    )
    monkeypatch.setattr(
        "aichiver.storage.factory.get_settings",
        lambda: settings,
    )
    with postgres_session_factory() as setup:
        setup.add(SiteAiPackage(id=0, is_active=True))
        setup.commit()

    with postgres_session_factory() as writer:
        archive = DirectArchive(writer, http=_UnusedArchiveHttp())
        capture = archive.store_response(
            FetchedResponse(
                requested_url="https://root-rollback.example/article",
                request_method="GET",
                request_body=None,
                request_content_type=None,
                body=b"operation-local archive bytes",
                status_code=200,
                content_type="text/plain",
                final_url="https://root-rollback.example/article",
            )
        )
        assert writer.get(GetCapture, capture.id) is not None
        writer.rollback()

    with postgres_session_factory() as reader:
        assert reader.scalar(sa.select(sa.func.count(SiteAiPackage.id))) == 1
        for model in (
            ApexDomain,
            FullDomain,
            GetUrl,
            GetUrlState,
            ArtifactFile,
            Artifact,
            GetCapture,
            ContentTypeCode,
        ):
            assert reader.scalar(sa.select(sa.func.count()).select_from(model)) == 0
