"""The shared Capture graph projection and database read boundary."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Integer, literal, select
from sqlalchemy.orm import Session, aliased, load_only
from sqlalchemy.sql.selectable import Subquery

from aichiver.artifact_identity import artifact_size_bytes
from aichiver.artifact_locator import ARTIFACT_OFFSET_BITS, unpack_artifact_id
from aichiver.capture.base import validate_http_status
from aichiver.capture_identity import CAPTURE_GENERATOR_SLOT, unpack_capture_id
from aichiver.db.models import (
    ApexDomain, Artifact, ArtifactFile, ContentTypeCode, FullDomain,
    GetCapture, GetUrl, PostCapture, PostUrl,
)
from aichiver.url_identity import canonical_wire_url, reconstruct_persisted_url


@dataclass(frozen=True, slots=True)
class CaptureGraph:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl | None
    full_domain_id: int | None
    subdomain: str | None
    apex_domain_id: int | None
    apex_hostname: str | None
    response_artifact: Artifact | None
    response_file_id: int | None
    response_written_bytes: int | None
    response_content_type_name: str | None
    request_artifact: Artifact | None = None
    request_file_id: int | None = None
    request_written_bytes: int | None = None
    request_content_type_name: str | None = None


def load_capture_graphs(
    db: Session, kind: str, capture_ids: Subquery,
) -> list[CaptureGraph]:
    """Read the selected kind in one outer-joined, identity-map-refreshed query.

    Join predicates prove reference equality; nullable projections expose
    missing rows to the verifier without discarding a corrupt Capture.
    """
    if kind == "get":
        capture, url = GetCapture, GetUrl
    elif kind == "post":
        capture, url = PostCapture, PostUrl
    else:
        raise ValueError("capture kind must be get or post")
    is_post = kind == "post"
    response = aliased(Artifact, name="response_artifact")
    response_file = aliased(ArtifactFile, name="response_artifact_file")
    response_type = aliased(ContentTypeCode, name="response_content_type")
    columns = [
        capture, url, FullDomain.id, FullDomain.subdomain,
        ApexDomain.id, ApexDomain.apex_hostname,
        response, response_file.id, response_file.written_bytes, response_type.name,
    ]
    statement = (
        select(*columns)
        .select_from(capture_ids)
        .join(capture, capture.id == capture_ids.c.capture_id)
        .outerjoin(url, url.id == capture.url_id)
        .outerjoin(FullDomain, FullDomain.id == url.full_domain_id)
        .outerjoin(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(response, response.id == (
            capture.response_artifact_id if is_post else capture.artifact_id
        ))
        .outerjoin(response_file, response_file.id == _packfile_of(response))
        .outerjoin(response_type, response_type.id == capture.content_type_code)
    )
    # Avoid loading scheduling/authoring facts that are irrelevant to a proof.
    options = [
        load_only(capture.id, capture.url_id, capture.content_type_code,
                  capture.http_status, capture.final_url_override,
                  *([capture.request_artifact_id, capture.response_artifact_id]
                    if is_post else [capture.artifact_id])),
        load_only(url.id, url.full_domain_id, url.is_https, url.path,
                  *([url.request_content_type_code] if is_post else [])),
        load_only(response.id, response.content_key),
    ]
    if is_post:
        request = aliased(Artifact, name="request_artifact")
        request_file = aliased(ArtifactFile, name="request_artifact_file")
        request_type = aliased(ContentTypeCode, name="request_content_type")
        statement = (
            statement.add_columns(request, request_file.id,
                                  request_file.written_bytes, request_type.name)
            .outerjoin(request, request.id == capture.request_artifact_id)
            .outerjoin(request_file, request_file.id == _packfile_of(request))
            .outerjoin(request_type, request_type.id == url.request_content_type_code)
        )
        options.append(load_only(request.id, request.content_key))
    rows = db.execute(
        statement.options(*options).order_by(capture.id.asc())
        .execution_options(populate_existing=True)
    ).all()
    return [CaptureGraph(kind, *row) for row in rows]


def _packfile_of(artifact):
    return artifact.id.op(">>")(literal(ARTIFACT_OFFSET_BITS, type_=Integer))


def validate_capture_graph(
    graph: CaptureGraph,
    *,
    expected_url: str | None = None,
    expected_request_artifact_id: int | None = None,
) -> str:
    """Verify one loaded graph and return its canonical persisted URL."""
    if not capture_id_is_current(graph.capture.id):
        raise ValueError("Capture uses an unsupported generator slot")
    if graph.url is None or graph.full_domain_id is None or graph.apex_domain_id is None:
        raise ValueError("Capture URL graph is incomplete")
    original_url = reconstruct_persisted_url(
        apex_hostname=graph.apex_hostname, subdomain=graph.subdomain,
        is_https=graph.url.is_https, path=graph.url.path,
    )
    if expected_url is not None and original_url != expected_url:
        raise ValueError("Capture belongs to a different URL identity")
    _validate_body(graph.response_artifact, graph.response_file_id,
                   graph.response_written_bytes, graph.response_content_type_name)
    if graph.kind == "post":
        _validate_body(graph.request_artifact, graph.request_file_id,
                       graph.request_written_bytes, graph.request_content_type_name)
        if (expected_request_artifact_id is not None
                and graph.request_artifact.id != expected_request_artifact_id):
            raise ValueError("request Artifact does not match the request body")
    validate_http_status(graph.capture.http_status)
    override = graph.capture.final_url_override
    if override is not None and (
        canonical_wire_url(override) != override or override == original_url
    ):
        raise ValueError("final URL override is invalid or redundant")
    return original_url


def _validate_body(artifact, file_id, written_bytes, content_type) -> None:
    if not artifact_is_complete(
        artifact, artifact_file_id=file_id, written_bytes=written_bytes,
    ):
        raise ValueError("Artifact is missing, corrupt or outside its packfile")
    if content_type is None or not content_type.strip():
        raise ValueError("Content-Type is missing or empty")


def capture_id_is_current(value: object) -> bool:
    try:
        return unpack_capture_id(value).generator_slot == CAPTURE_GENERATOR_SLOT
    except (TypeError, ValueError, OverflowError):
        return False


def artifact_is_complete(
    artifact: Artifact | None, *, artifact_file_id: int | None, written_bytes: int | None,
) -> bool:
    if artifact is None or written_bytes is None:
        return False
    try:
        file_id, offset = unpack_artifact_id(artifact.id)
    except (TypeError, ValueError, OverflowError):
        return False
    # Size and hash are projections of the UUID, not independently stored values.
    return (
        artifact_file_id == file_id
        and written_bytes >= offset + artifact_size_bytes(artifact.content_key)
    )
