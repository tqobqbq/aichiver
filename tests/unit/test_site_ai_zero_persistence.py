from __future__ import annotations

from collections.abc import Iterator
from ipaddress import ip_address
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from webarchiver.application.archive_capture import (
    ArchiveCaptureRequest,
    ArchiveCaptureService,
)
from webarchiver.capture.base import CaptureResult
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    SiteAiPackage,
    SweepCompletion,
    SweepState,
)
from webarchiver.replay import capture_lookup
from webarchiver.request_identity import (
    DEFAULT_MULTIPART_BOUNDARY,
    normalize_http_body_identity,
)
from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    InProcessGateBackend,
)
from webarchiver.route_packages.routing import RouteAdmissionController, RouteState
from webarchiver.site_ai import tool_live_fetch
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance
from webarchiver.site_ai.router_runtime import RouterExecutionResult
from webarchiver.storage.local_backend import LocalArtifactStorage
from webarchiver.storage.shared import path_digest

_CONTENT_MODELS = (
    ArtifactFile,
    Artifact,
    GetUrl,
    PostUrl,
    GetCapture,
    PostCapture,
)


@pytest.fixture()
def db(tmp_path, monkeypatch, postgres_session: Session) -> Iterator[Session]:
    storage = LocalArtifactStorage(
        str(tmp_path / "artifacts"),
        packfile_max_bytes=1024 * 1024,
    )
    monkeypatch.setattr(
        "webarchiver.storage.shared.build_artifact_storage",
        lambda: storage,
    )
    monkeypatch.setattr(capture_lookup, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )
    monkeypatch.setenv(tool_live_fetch.LIVE_EXPLORE_ENV, "1")

    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.flush()
    postgres_session.commit()
    yield postgres_session


def _content_counts(db: Session) -> dict[str, int]:
    return {
        model.__tablename__: int(
            db.scalar(select(func.count()).select_from(model)) or 0
        )
        for model in _CONTENT_MODELS
    }


def test_live_fetch_returns_bounded_observation_without_archiving(
    db: Session,
    monkeypatch,
) -> None:
    page = b"<html><head><title>Observed</title></head><body>live</body></html>"
    monkeypatch.setattr(
        tool_live_fetch,
        "apex_throttle",
        lambda: SimpleNamespace(
            reserve=lambda *_args, **_kwargs: SimpleNamespace(
                allowed=True,
                retry_after_seconds=0.0,
                cost=1,
            )
        ),
    )

    from webarchiver.capture import requests_capture

    monkeypatch.setattr(
        requests_capture,
        "fetch_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="text/html; charset=utf-8",
            html=page.decode(),
            raw_bytes=page,
        ),
    )
    before = _content_counts(db)

    result = tool_live_fetch.fetch_live_url(
        SimpleNamespace(
            db=db,
            apex_domain_id=1,
            apex_hostname="example.test",
            live_fetch_provenance=LiveFetchProvenance.create(
                apex_hostname="example.test"
            ),
        ),
        {
            "url": "https://example.test/live",
            "route_id": tool_live_fetch.DIRECT_FETCH_ROUTE_ID,
        },
    )

    assert result["status"] == "ok"
    assert result["title"] == "Observed"
    assert result["body_bytes"] == len(page)
    assert "<body>live</body>" in str(result["body_head"])
    assert {
        "capture_id",
        "url_id",
        "artifact_id",
        "stored_artifact",
        "superseded_previous_captures",
    }.isdisjoint(result)
    assert _content_counts(db) == before


def test_frontier_none_result_is_success_and_advances_watermark(db: Session) -> None:
    from webarchiver.application.frontier import FrontierRunner

    apex = ApexDomain(
        apex_hostname="example.test",
        site_ai_package_id=0,
    )
    db.add(apex)
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    url = GetUrl(
        full_domain_id=domain.id,
        is_https=True,
        path="/frontier",
        path_digest=path_digest("/frontier"),
        original_url="https://example.test/frontier",
        topic_score=50,
    )
    db.add(url)
    db.commit()
    before = _content_counts(db)

    state = RouteState(
        apex_id=apex.id,
        current_package_id=0,
        pending_package_id=None,
        waiting=False,
        package_status="active",
        runtime_revision="test-release",
        runtime_snapshot=object(),
    )

    class Reader:
        def read(self, apex_id: int):
            assert apex_id == apex.id
            return state

    class Transaction:
        def control_execute(self, statement, parameters):
            sql = str(statement)
            if "UPDATE ONLY public.get_urls" in sql:
                row = db.get(GetUrl, int(parameters["url_id"]))
                matches = (
                    row is not None
                    and not row.is_deleted
                    and row.suppression_reason is None
                    and row.last_attempted_at
                    == parameters["expected_last_attempted_at"]
                )
                if matches:
                    row.last_attempted_at = parameters["finished_at"]
                    row.last_success_at = parameters["finished_at"]
                    row.last_error_kind = None
                    row.consecutive_failures = 0
                    db.flush()
                return PlatformResult(rowcount=1 if matches else 0)
            if "INSERT INTO public.sweep_completions" in sql:
                url_id = int(parameters["url_id"])
                marker = db.get(SweepCompletion, url_id)
                if marker is None:
                    db.add(SweepCompletion(url_id=url_id))
                    db.flush()
                return PlatformResult(rowcount=1 if marker is None else 0)
            raise AssertionError(f"unexpected platform SQL: {sql}")

    class Execution:
        def __init__(self) -> None:
            self.admissions = RouteAdmissionController(
                backend=InProcessGateBackend(),
                reader=Reader(),
                quarantine=ExecutionGateQuarantine(),
            )

        def execute_admitted(self, admission, request, *, before_commit=None):
            assert admission.package_id == 0
            assert request["url"] == url.original_url
            assert before_commit is not None
            before_commit(Transaction(), None)
            db.commit()
            return RouterExecutionResult(package_id=0, value=None)

    runner = FrontierRunner(
        package_execution=Execution(),
        flush_every=1,
        min_round_interval_seconds=0.0,
    )

    result = runner.run_next(db)

    assert result == {
        "url": url.original_url,
        "url_id": url.id,
        "topic_score": url.topic_score,
        "status": "completed",
        "package_id": 0,
        "result": None,
    }
    db.refresh(url)
    assert url.last_attempted_at is not None
    assert url.last_success_at is not None
    assert url.last_capture_id is None
    assert url.last_error_kind is None
    assert url.consecutive_failures == 0
    assert db.get(SweepState, 1).cursor == url.id
    assert db.get(SweepCompletion, url.id) is None
    assert runner.sweep.status()["watermark"] == url.id
    assert _content_counts(db) == before


def test_explicit_archive_capture_creates_complete_graph_and_replays_bytes(
    db: Session,
) -> None:
    url = "https://example.test/archive"
    request_body = b'{"query":"zero-persistence"}'
    request_content_type = "application/json"
    response_body = b'{"archived":true}'

    service = ArchiveCaptureService(
        transport=lambda request, _execution_scope: CaptureResult(
            request_url=request.url,
            final_url=request.url,
            status_code=201,
            content_type="application/json",
            raw_bytes=response_body,
        )
    )

    result = service.capture(
        db,
        ArchiveCaptureRequest(
            url=url,
            method="post",
            body=request_body,
            content_type=request_content_type,
        ),
        execution_scope=SimpleNamespace(
            assert_active=lambda: None,
            quarantine=lambda _cause=None: None,
        ),
    )
    db.commit()

    assert _content_counts(db) == {
        "artifact_files": 1,
        "artifacts": 2,
        "get_urls": 0,
        "post_urls": 1,
        "get_captures": 0,
        "post_captures": 1,
    }
    capture = db.get(PostCapture, result.capture_id)
    post_url = db.get(PostUrl, result.url_id)
    assert result.request_artifact_id is not None
    request_artifact = db.get(Artifact, result.request_artifact_id)
    response_artifact = db.get(Artifact, result.artifact_id)
    assert capture is not None
    assert post_url is not None
    assert request_artifact is not None
    assert response_artifact is not None
    assert capture.url_id == post_url.id == result.url_id
    assert (
        capture.request_artifact_id == request_artifact.id == result.request_artifact_id
    )
    assert capture.response_artifact_id == response_artifact.id == result.artifact_id
    assert request_artifact.id != response_artifact.id

    identity = normalize_http_body_identity(request_content_type, request_body)
    assert (
        capture_lookup.build_artifact_storage().get_bytes(request_artifact.storage_path)
        == identity.body
    )
    replay = capture_lookup.nearest_post_capture(
        db,
        url,
        identity,
        capture_lookup.capture_second(result.finished_at),
    )
    assert replay is not None
    assert replay.kind == "post"
    assert replay.capture.id == result.capture_id
    assert replay.artifact.id == result.artifact_id
    assert capture_lookup.read_selection_bytes(replay) == response_body


def test_archive_capture_multipart_post_stores_marker_and_fixed_body_identity(
    db: Session,
) -> None:
    source_boundary = "BrowserBoundaryABC123"
    marker = source_boundary.encode("ascii")
    request_body = b"\r\n".join(
        (
            b"--" + marker,
            b'Content-Disposition: form-data; name="value"',
            b"",
            b"archived",
            b"--" + marker + b"--",
        )
    )
    service = ArchiveCaptureService(
        transport=lambda request, _execution_scope: CaptureResult(
            request_url=request.url,
            final_url=request.url,
            status_code=201,
            content_type="text/plain",
            raw_bytes=b"ok",
        )
    )

    result = service.capture(
        db,
        ArchiveCaptureRequest(
            url="https://example.test/multipart",
            method="post",
            body=request_body,
            content_type=f"multipart/form-data; boundary={source_boundary}",
        ),
        execution_scope=SimpleNamespace(
            assert_active=lambda: None,
            quarantine=lambda _cause=None: None,
        ),
    )
    db.commit()

    post_url = db.get(PostUrl, result.url_id)
    request_artifact = db.get(Artifact, result.request_artifact_id)
    assert post_url is not None
    assert request_artifact is not None
    content_type = db.get(ContentTypeCode, post_url.request_content_type_code)
    assert content_type is not None
    assert content_type.name == "multipart/form-data; boundary"
    assert source_boundary not in content_type.name
    assert DEFAULT_MULTIPART_BOUNDARY not in content_type.name
    persisted_request = capture_lookup.build_artifact_storage().get_bytes(
        request_artifact.storage_path
    )
    assert b"--" + marker not in persisted_request
    assert (
        persisted_request.count(b"--" + DEFAULT_MULTIPART_BOUNDARY.encode("ascii")) == 2
    )


@pytest.mark.parametrize(
    "media_type",
    ("multipart/x-mixed-replace", "application/x-boundary-stream"),
)
def test_archive_capture_normalizes_any_incomplete_boundary_response(
    db: Session,
    media_type: str,
) -> None:
    source_boundary = "RemoteDelimiterABC"
    response_body = (
        b"--RemoteDelimiterABC\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"\r\n"
        b"partial JPEG payload"
    )
    service = ArchiveCaptureService(
        transport=lambda request, _execution_scope: CaptureResult(
            request_url=request.url,
            final_url=request.url,
            status_code=200,
            content_type=f"{media_type}; boundary={source_boundary}",
            raw_bytes=response_body,
        )
    )

    result = service.capture(
        db,
        ArchiveCaptureRequest(url="https://example.test/live-stream"),
        execution_scope=SimpleNamespace(
            assert_active=lambda: None,
            quarantine=lambda _cause=None: None,
        ),
    )
    db.commit()

    capture = db.get(GetCapture, result.capture_id)
    response_artifact = db.get(Artifact, result.artifact_id)
    assert capture is not None
    assert response_artifact is not None
    content_type = db.get(ContentTypeCode, capture.content_type_code)
    assert content_type is not None
    assert content_type.name == f"{media_type}; boundary"
    assert source_boundary not in content_type.name
    assert DEFAULT_MULTIPART_BOUNDARY not in content_type.name
    expected_body = response_body.replace(
        b"--" + source_boundary.encode("ascii"),
        b"--" + DEFAULT_MULTIPART_BOUNDARY.encode("ascii"),
        1,
    )
    assert (
        capture_lookup.build_artifact_storage().get_bytes(
            response_artifact.storage_path
        )
        == expected_body
    )
    assert result.content_type == f"{media_type}; boundary"
