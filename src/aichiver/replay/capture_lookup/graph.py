"""Replay graph loading and materialization."""

from __future__ import annotations

from sqlalchemy import Integer, literal, select
from sqlalchemy.orm import Session, aliased, load_only
from sqlalchemy.sql.selectable import Subquery

from aichiver.artifact_locator import ARTIFACT_OFFSET_BITS
from aichiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    ProxyEndpoint,
)

from .models import ReplayGraphError, ReplaySelection, _ReplayGraph
from .validation import _required, _validate_graph, capture_second


def _get_graphs(db: Session, capture_ids: Subquery) -> list[_ReplayGraph]:
    statement = (
        select(
            GetCapture,
            GetUrl,
            FullDomain.id,
            FullDomain.apex_domain_id,
            FullDomain.subdomain,
            ApexDomain.id,
            ApexDomain.apex_hostname,
            Artifact,
            ArtifactFile.id,
            ArtifactFile.written_bytes,
            ContentTypeCode.id,
            ContentTypeCode.name,
            ProxyEndpoint.id,
        )
        .select_from(capture_ids)
        .join(GetCapture, GetCapture.id == capture_ids.c.capture_id)
        .outerjoin(GetUrl, GetUrl.id == GetCapture.url_id)
        .outerjoin(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(Artifact, Artifact.id == GetCapture.artifact_id)
        .outerjoin(
            ArtifactFile,
            ArtifactFile.id
            == Artifact.id.op(">>")(
                literal(ARTIFACT_OFFSET_BITS, type_=Integer)
            ),
        )
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .outerjoin(ProxyEndpoint, ProxyEndpoint.id == GetCapture.proxy_endpoint_id)
        .options(
            load_only(
                GetCapture.id,
                GetCapture.artifact_id,
                GetCapture.url_id,
                GetCapture.content_type_code,
                GetCapture.proxy_endpoint_id,
                GetCapture.http_status,
                GetCapture.final_url_override,
            ),
            load_only(
                GetUrl.id,
                GetUrl.full_domain_id,
                GetUrl.is_https,
                GetUrl.path_digest,
                GetUrl.path,
            ),
            load_only(
                Artifact.id,
                Artifact.content_key,
            ),
        )
        .order_by(GetCapture.id.asc())
        .execution_options(populate_existing=True)
    )
    return [
        _ReplayGraph(
            kind="get",
            capture=capture,
            url=url,
            full_domain_id=full_domain_id,
            full_domain_apex_id=full_domain_apex_id,
            subdomain=subdomain,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
            response_artifact=artifact,
            response_file_id=response_file_id,
            response_written_bytes=response_written_bytes,
            response_content_type_id=response_content_type_id,
            response_content_type_name=response_content_type_name,
            proxy_id=proxy_id,
        )
        for (
            capture,
            url,
            full_domain_id,
            full_domain_apex_id,
            subdomain,
            apex_domain_id,
            apex_hostname,
            artifact,
            response_file_id,
            response_written_bytes,
            response_content_type_id,
            response_content_type_name,
            proxy_id,
        ) in db.execute(statement).all()
    ]

def _post_graphs(db: Session, capture_ids: Subquery) -> list[_ReplayGraph]:
    response_artifact = aliased(Artifact, name="response_artifact")
    request_artifact = aliased(Artifact, name="request_artifact")
    response_file = aliased(ArtifactFile, name="response_artifact_file")
    request_file = aliased(ArtifactFile, name="request_artifact_file")
    response_content_type = aliased(ContentTypeCode, name="response_content_type")
    request_content_type = aliased(ContentTypeCode, name="request_content_type")
    statement = (
        select(
            PostCapture,
            PostUrl,
            FullDomain.id,
            FullDomain.apex_domain_id,
            FullDomain.subdomain,
            ApexDomain.id,
            ApexDomain.apex_hostname,
            response_artifact,
            response_file.id,
            response_file.written_bytes,
            response_content_type.id,
            response_content_type.name,
            ProxyEndpoint.id,
            request_artifact,
            request_file.id,
            request_file.written_bytes,
            request_content_type.id,
            request_content_type.name,
        )
        .select_from(capture_ids)
        .join(PostCapture, PostCapture.id == capture_ids.c.capture_id)
        .outerjoin(PostUrl, PostUrl.id == PostCapture.url_id)
        .outerjoin(FullDomain, FullDomain.id == PostUrl.full_domain_id)
        .outerjoin(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .outerjoin(
            response_artifact,
            response_artifact.id == PostCapture.response_artifact_id,
        )
        .outerjoin(
            response_file,
            response_file.id
            == response_artifact.id.op(">>")(
                literal(ARTIFACT_OFFSET_BITS, type_=Integer)
            ),
        )
        .outerjoin(
            response_content_type,
            response_content_type.id == PostCapture.content_type_code,
        )
        .outerjoin(ProxyEndpoint, ProxyEndpoint.id == PostCapture.proxy_endpoint_id)
        .outerjoin(
            request_artifact,
            request_artifact.id == PostCapture.request_artifact_id,
        )
        .outerjoin(
            request_file,
            request_file.id
            == request_artifact.id.op(">>")(
                literal(ARTIFACT_OFFSET_BITS, type_=Integer)
            ),
        )
        .outerjoin(
            request_content_type,
            request_content_type.id == PostUrl.request_content_type_code,
        )
        .options(
            load_only(
                PostCapture.id,
                PostCapture.request_artifact_id,
                PostCapture.response_artifact_id,
                PostCapture.url_id,
                PostCapture.content_type_code,
                PostCapture.proxy_endpoint_id,
                PostCapture.http_status,
                PostCapture.final_url_override,
            ),
            load_only(
                PostUrl.id,
                PostUrl.full_domain_id,
                PostUrl.request_content_type_code,
                PostUrl.is_https,
                PostUrl.path_digest,
                PostUrl.path,
            ),
            load_only(
                response_artifact.id,
                response_artifact.content_key,
            ),
            load_only(
                request_artifact.id,
                request_artifact.content_key,
            ),
        )
        .order_by(PostCapture.id.asc())
        .execution_options(populate_existing=True)
    )
    return [
        _ReplayGraph(
            kind="post",
            capture=capture,
            url=url,
            full_domain_id=full_domain_id,
            full_domain_apex_id=full_domain_apex_id,
            subdomain=subdomain,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
            response_artifact=response,
            response_file_id=response_file_id,
            response_written_bytes=response_written_bytes,
            response_content_type_id=response_content_type_id,
            response_content_type_name=response_content_type_name,
            proxy_id=proxy_id,
            request_artifact=request,
            request_file_id=request_file_id,
            request_written_bytes=request_written_bytes,
            request_content_type_id=request_content_type_id,
            request_content_type_name=request_content_type_name,
        )
        for (
            capture,
            url,
            full_domain_id,
            full_domain_apex_id,
            subdomain,
            apex_domain_id,
            apex_hostname,
            response,
            response_file_id,
            response_written_bytes,
            response_content_type_id,
            response_content_type_name,
            proxy_id,
            request,
            request_file_id,
            request_written_bytes,
            request_content_type_id,
            request_content_type_name,
        ) in db.execute(statement).all()
    ]

def _select_nearest_graph(
    candidates: list[_ReplayGraph],
    target_second: int | None,
) -> _ReplayGraph | None:
    if not candidates:
        return None
    if target_second is None:
        return candidates[0]

    def nearest_key(graph: _ReplayGraph) -> tuple[int, int]:
        second = capture_second(graph.capture)
        return abs(second - target_second), second

    return min(candidates, key=nearest_key)

def _selection_from_graph(
    graph: _ReplayGraph,
    *,
    expected_url: str | None,
    probe_candidate_count: int | None = None,
    expected_request_artifact_id: int | None = None,
) -> ReplaySelection:
    try:
        original_url = _validate_graph(
            graph,
            expected_url=expected_url,
            expected_request_artifact_id=expected_request_artifact_id,
        )
        second = capture_second(graph.capture)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ReplayGraphError(
            f"archived {graph.kind} capture {getattr(graph.capture, 'id', '?')} graph is invalid"
        ) from exc
    response_artifact = _required(graph.response_artifact, "response Artifact")
    response_content_type = _required(
        graph.response_content_type_name,
        "response Content-Type",
    )
    url = _required(graph.url, "URL")
    return ReplaySelection(
        kind=graph.kind,
        capture=graph.capture,
        url=url,
        artifact=response_artifact,
        original_url=original_url,
        capture_second=second,
        response_content_type=response_content_type.strip(),
        request_artifact=graph.request_artifact,
        request_content_type=(
            graph.request_content_type_name.strip()
            if graph.request_content_type_name is not None
            else None
        ),
        probe_candidate_count=probe_candidate_count,
    )
