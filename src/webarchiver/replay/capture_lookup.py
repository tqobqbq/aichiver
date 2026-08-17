from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import TypeVar
from uuid import UUID

from sqlalchemy import (
    Integer,
    and_,
    column,
    literal,
    select,
    true,
    union_all,
    values,
)
from sqlalchemy.orm import Session, aliased, load_only
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES, artifact_content_key
from webarchiver.artifact_locator import ARTIFACT_OFFSET_BITS
from webarchiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    capture_finished_at,
    capture_second_boundary,
    unpack_capture_id,
)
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
    ProxyEndpoint,
)
from webarchiver.request_identity import NormalizedRequestIdentity
from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import (
    find_get_url_by_identity,
    find_post_url_by_identity,
)
from webarchiver.time import (
    PROJECT_EPOCH_UTC,
    PROJECT_SECOND_HORIZON_UTC,
    unix_seconds,
)
from webarchiver.url_identity import (
    canonical_wire_url,
    path_digest,
    persisted_url_identity,
    reconstruct_persisted_url,
)


_PROJECT_EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)
_PROJECT_HORIZON_UNIX_SECOND = unix_seconds(PROJECT_SECOND_HORIZON_UTC)
MAX_CAPTURE_SELECTION_BATCH_SIZE = 256
MAX_GET_CAPTURE_IDENTITY_PROBES = 256
_T = TypeVar("_T")


class ReplayStorageError(RuntimeError):
    """A selected archive graph or its immutable payload is unavailable."""


class ReplayGraphError(ReplayStorageError):
    """The nearest Capture exists but its required graph is incomplete."""


@dataclass(frozen=True, slots=True)
class ReplaySelection:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl
    artifact: Artifact
    original_url: str
    capture_second: int
    response_content_type: str
    # Only nearest replay performs boundary probes. History/direct-ID callers
    # leave this unset instead of pretending a page size is a probe count.
    probe_candidate_count: int | None = None
    request_artifact: Artifact | None = None
    request_content_type: str | None = None


@dataclass(frozen=True, slots=True)
class _ReplayGraph:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl | None
    full_domain_id: int | None
    full_domain_apex_id: int | None
    subdomain: str | None
    apex_domain_id: int | None
    apex_hostname: str | None
    response_artifact: Artifact | None
    response_file_id: int | None
    response_written_bytes: int | None
    response_content_type_id: int | None
    response_content_type_name: str | None
    proxy_id: int | None
    request_artifact: Artifact | None = None
    request_file_id: int | None = None
    request_written_bytes: int | None = None
    request_content_type_id: int | None = None
    request_content_type_name: str | None = None


def get_url_rows(db: Session, url: str) -> tuple[GetUrl, ...]:
    row = find_get_url_by_identity(db, url)
    return () if row is None else (row,)


def get_capture_record_page(
    db: Session,
    url: str,
    *,
    after_capture_id: int | None,
    limit: int,
) -> list[ReplaySelection]:
    """Load one ascending GET Timemap page with an ID keyset boundary.

    ``limit`` deliberately includes any caller-requested lookahead row.
    """

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("capture page limit must be a positive integer")
    if after_capture_id is not None:
        validate_capture_id(after_capture_id)
    original_url = canonical_wire_url(url)
    url_row = find_get_url_by_identity(db, original_url)
    if url_row is None:
        return []
    ids = select(GetCapture.id.label("capture_id")).where(
        GetCapture.url_id == int(url_row.id)
    )
    if after_capture_id is not None:
        ids = ids.where(GetCapture.id > after_capture_id)
    capture_ids = (
        ids.order_by(GetCapture.id.asc())
        .limit(limit)
        .subquery("get_capture_page")
    )
    return [
        _selection_from_graph(graph, expected_url=original_url)
        for graph in _get_graphs(db, capture_ids)
    ]


def latest_get_capture_selections(
    db: Session,
    urls: Iterable[str],
) -> dict[str, ReplaySelection]:
    """Load verified latest GET Captures for a small exact-identity batch.

    A VALUES relation bounds the requested identities.  PostgreSQL resolves
    those identities in one join and performs one ``ORDER BY id DESC LIMIT 1``
    lateral index probe per matching URL.  The selected Capture rows then pass
    through the same complete graph verifier as ordinary replay.
    """

    raw_urls = list(islice(urls, MAX_GET_CAPTURE_IDENTITY_PROBES + 1))
    if len(raw_urls) > MAX_GET_CAPTURE_IDENTITY_PROBES:
        raise ValueError(
            "GET Capture identity batch exceeds "
            f"{MAX_GET_CAPTURE_IDENTITY_PROBES} URLs"
        )

    probes: dict[tuple[str, str | None, bool, UUID, str], str] = {}
    for value in raw_urls:
        if not isinstance(value, str):
            raise ValueError("GET Capture identity batch requires URL strings")
        canonical = canonical_wire_url(value)
        scheme, _hostname, path = persisted_url_identity(canonical)
        apex, subdomain = extract_domain_parts(canonical)
        if not apex:
            raise ValueError("GET Capture identity URL has no registrable apex")
        key = (
            apex,
            subdomain,
            scheme == "https",
            path_digest(path),
            path,
        )
        probes.setdefault(key, canonical)
    if not probes:
        return {}

    requested = values(
        column("apex_hostname", ApexDomain.apex_hostname.type),
        column("subdomain", FullDomain.subdomain.type),
        column("is_https", GetUrl.is_https.type),
        column("path_digest", GetUrl.path_digest.type),
        column("path", GetUrl.path.type),
        name="requested_get_url_identities",
    ).data(list(probes))
    latest_capture = (
        select(GetCapture.id.label("capture_id"))
        .where(GetCapture.url_id == GetUrl.id)
        .order_by(GetCapture.id.desc())
        .limit(1)
        .lateral("latest_get_capture")
    )
    capture_ids = (
        select(latest_capture.c.capture_id)
        .select_from(requested)
        .join(
            ApexDomain,
            ApexDomain.apex_hostname == requested.c.apex_hostname,
        )
        .join(
            FullDomain,
            and_(
                FullDomain.apex_domain_id == ApexDomain.id,
                FullDomain.subdomain.is_not_distinct_from(requested.c.subdomain),
            ),
        )
        .join(
            GetUrl,
            and_(
                GetUrl.full_domain_id == FullDomain.id,
                GetUrl.is_https == requested.c.is_https,
                GetUrl.path_digest == requested.c.path_digest,
                GetUrl.path == requested.c.path,
            ),
        )
        .join(latest_capture, true())
        .subquery("latest_requested_get_captures")
    )

    requested_urls = set(probes.values())
    selections: dict[str, ReplaySelection] = {}
    for graph in _get_graphs(db, capture_ids):
        selection = _selection_from_graph(graph, expected_url=None)
        original_url = selection.original_url
        if original_url not in requested_urls or original_url in selections:
            raise ReplayGraphError(
                "latest GET Capture identity batch returned an inconsistent graph"
            )
        selections[original_url] = selection
    return selections


def capture_selection(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplaySelection | None:
    """Load and verify one complete Capture graph by its durable identity."""

    validate_capture_id(capture_id)
    if capture_kind == "get":
        ids = (
            select(GetCapture.id.label("capture_id"))
            .where(GetCapture.id == capture_id)
            .subquery("selected_get_capture")
        )
        graphs = _get_graphs(db, ids)
    elif capture_kind == "post":
        ids = (
            select(PostCapture.id.label("capture_id"))
            .where(PostCapture.id == capture_id)
            .subquery("selected_post_capture")
        )
        graphs = _post_graphs(db, ids)
    else:
        raise ValueError("capture kind must be get or post")
    if not graphs:
        return None
    return _selection_from_graph(graphs[0], expected_url=None)


def capture_selections(
    db: Session,
    *,
    capture_kind: str,
    capture_ids: Iterable[int],
) -> list[ReplaySelection]:
    """Load a small, caller-ordered set of complete Capture graphs.

    This is the batch counterpart to :func:`capture_selection` for bounded
    public list views.  Every requested identity must still exist and verify;
    a missing row is treated as an incomplete graph so callers never publish
    a partially verified page.
    """

    raw_ids = list(islice(capture_ids, MAX_CAPTURE_SELECTION_BATCH_SIZE + 1))
    if len(raw_ids) > MAX_CAPTURE_SELECTION_BATCH_SIZE:
        raise ValueError(
            "Capture selection batch exceeds "
            f"{MAX_CAPTURE_SELECTION_BATCH_SIZE} rows"
        )
    ids = [validate_capture_id(value) for value in raw_ids]
    if len(set(ids)) != len(ids):
        raise ValueError("Capture selection batch contains duplicate ids")
    if not ids:
        return []

    if capture_kind == "get":
        model = GetCapture
        graph_loader = _get_graphs
    elif capture_kind == "post":
        model = PostCapture
        graph_loader = _post_graphs
    else:
        raise ValueError("capture kind must be get or post")
    selected_ids = (
        select(model.id.label("capture_id"))
        .where(model.id.in_(ids))
        .subquery(f"selected_{capture_kind}_captures")
    )
    selections = [
        _selection_from_graph(graph, expected_url=None)
        for graph in graph_loader(db, selected_ids)
    ]
    by_id = {int(selection.capture.id): selection for selection in selections}
    if len(by_id) != len(ids) or any(capture_id not in by_id for capture_id in ids):
        raise ReplayGraphError(
            f"one or more requested {capture_kind} capture graphs are incomplete"
        )
    return [by_id[capture_id] for capture_id in ids]


def recent_capture_selections(
    db: Session,
    *,
    capture_kind: str,
    limit: int,
) -> list[ReplaySelection]:
    """Load a bounded, newest-first set of complete Capture graphs."""

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("capture selection limit must be a positive integer")
    if capture_kind == "get":
        ids = (
            select(GetCapture.id.label("capture_id"))
            .order_by(GetCapture.id.desc())
            .limit(limit)
            .subquery("recent_get_captures")
        )
        graphs = _get_graphs(db, ids)
    elif capture_kind == "post":
        ids = (
            select(PostCapture.id.label("capture_id"))
            .order_by(PostCapture.id.desc())
            .limit(limit)
            .subquery("recent_post_captures")
        )
        graphs = _post_graphs(db, ids)
    else:
        raise ValueError("capture kind must be get or post")
    selections = [
        _selection_from_graph(graph, expected_url=None)
        for graph in graphs
    ]
    return sorted(selections, key=lambda item: int(item.capture.id), reverse=True)


def domain_capture_selections(
    db: Session,
    *,
    capture_kind: str,
    apex_domain_id: int,
    max_capture_id: int | None,
    limit: int,
) -> list[ReplaySelection]:
    """Load one newest-first, graph-verified Capture page for an apex."""

    _integer_id(apex_domain_id, "apex domain id")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("capture selection limit must be a positive integer")
    if max_capture_id is not None and (
        isinstance(max_capture_id, bool)
        or not isinstance(max_capture_id, int)
        or max_capture_id < 0
    ):
        raise ValueError("maximum Capture id must be a non-negative integer")
    if capture_kind == "get":
        capture_model, url_model = GetCapture, GetUrl
    elif capture_kind == "post":
        capture_model, url_model = PostCapture, PostUrl
    else:
        raise ValueError("capture kind must be get or post")
    ids = (
        select(capture_model.id.label("capture_id"))
        .join(url_model, url_model.id == capture_model.url_id)
        .join(FullDomain, FullDomain.id == url_model.full_domain_id)
        .where(FullDomain.apex_domain_id == apex_domain_id)
    )
    if max_capture_id is not None:
        ids = ids.where(capture_model.id <= max_capture_id)
    capture_ids = (
        ids.order_by(capture_model.id.desc())
        .limit(limit)
        .subquery(f"domain_{capture_kind}_captures")
    )
    graphs = (
        _get_graphs(db, capture_ids)
        if capture_kind == "get"
        else _post_graphs(db, capture_ids)
    )
    return sorted(
        (
            _selection_from_graph(graph, expected_url=None)
            for graph in graphs
        ),
        key=lambda selection: int(selection.capture.id),
        reverse=True,
    )


def nearest_get_capture(
    db: Session,
    url: str,
    target_second: int | None,
) -> ReplaySelection | None:
    if target_second is not None:
        _validate_target_second(target_second)
    original_url = canonical_wire_url(url)
    url_row = find_get_url_by_identity(db, original_url)
    if url_row is None:
        return None
    candidate_ids = _candidate_ids(
        GetCapture,
        (GetCapture.url_id == int(url_row.id),),
        target_second,
    )
    graphs = _get_graphs(db, candidate_ids)
    selected = _select_nearest_graph(graphs, target_second)
    return (
        _selection_from_graph(
            selected,
            expected_url=original_url,
            probe_candidate_count=len(graphs),
        )
        if selected is not None
        else None
    )


def nearest_post_capture(
    db: Session,
    url: str,
    request: NormalizedRequestIdentity,
    target_second: int,
) -> ReplaySelection | None:
    _validate_target_second(target_second)
    original_url = canonical_wire_url(url)
    url_row = find_post_url_by_identity(db, original_url, request.content_type)
    if url_row is None:
        return None
    request_artifact = _exact_request_artifact(db, request.body)
    if request_artifact is None:
        return None
    candidate_ids = _candidate_ids(
        PostCapture,
        (
            PostCapture.request_artifact_id == int(request_artifact.id),
            PostCapture.url_id == int(url_row.id),
        ),
        target_second,
    )
    graphs = _post_graphs(db, candidate_ids)
    selected = _select_nearest_graph(graphs, target_second)
    return (
        _selection_from_graph(
            selected,
            expected_url=original_url,
            probe_candidate_count=len(graphs),
            expected_request_artifact_id=int(request_artifact.id),
        )
        if selected is not None
        else None
    )


def read_selection_bytes(selection: ReplaySelection) -> bytes:
    try:
        payload = build_artifact_storage().get_bytes(selection.artifact.storage_path)
    except Exception as exc:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is unavailable"
        ) from exc
    if not isinstance(payload, bytes) or len(payload) != int(selection.artifact.size_bytes):
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is corrupt"
        )
    if artifact_content_key(payload) != selection.artifact.content_key:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload digest is invalid"
        )
    return payload


def response_content_type(selection: ReplaySelection) -> str:
    """Return the response codebook value loaded by the nearest graph query."""

    return selection.response_content_type


def response_status(selection: ReplaySelection) -> int:
    value = selection.capture.http_status
    return int(value) if isinstance(value, int) and 100 <= value <= 599 else 200


def capture_second(capture_or_id: object) -> int:
    """Decode one Capture ID to public Unix seconds."""

    capture_id = (
        capture_or_id
        if isinstance(capture_or_id, int) and not isinstance(capture_or_id, bool)
        else getattr(capture_or_id, "id", None)
    )
    if not isinstance(capture_id, int) or isinstance(capture_id, bool):
        raise TypeError("capture must expose an integer id")
    return unix_seconds(capture_finished_at(capture_id))


def _exact_request_artifact(db: Session, body: bytes) -> Artifact | None:
    return (
        db.query(Artifact)
        .filter(Artifact.content_key == artifact_content_key(body))
        .one_or_none()
    )


def _candidate_ids(
    model: type[GetCapture] | type[PostCapture],
    identity_predicates: tuple[ColumnElement[bool], ...],
    target_second: int | None,
) -> Subquery:
    """Build one/two bounded index probes, to be outer-joined in one statement."""

    if target_second is None:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.desc())
            .limit(1)
            .subquery("latest_capture")
        )

    _validate_target_second(target_second)
    if target_second < _PROJECT_EPOCH_UNIX_SECOND:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.asc())
            .limit(1)
            .subquery("earliest_capture")
        )
    if target_second > _PROJECT_HORIZON_UNIX_SECOND:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.desc())
            .limit(1)
            .subquery("latest_capture")
        )

    project_second = target_second - _PROJECT_EPOCH_UNIX_SECOND
    boundary = capture_second_boundary(project_second)
    left = (
        select(model.id.label("capture_id"))
        .where(*identity_predicates, model.id < boundary)
        .order_by(model.id.desc())
        .limit(1)
    )
    right = (
        select(model.id.label("capture_id"))
        .where(*identity_predicates, model.id >= boundary)
        .order_by(model.id.asc())
        .limit(1)
    )
    return union_all(left, right).subquery("nearest_capture_candidates")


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


def _validate_graph(
    graph: _ReplayGraph,
    *,
    expected_url: str | None,
    expected_request_artifact_id: int | None,
) -> str:
    capture = graph.capture
    capture_id = _integer_id(capture.id, "Capture id")
    parts = unpack_capture_id(capture_id)
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("Capture uses an unsupported generator slot")
    url = _required(graph.url, "URL")
    full_domain_id = _integer_id(graph.full_domain_id, "full-domain id")
    full_domain_apex_id = _integer_id(
        graph.full_domain_apex_id,
        "full-domain apex id",
    )
    apex_domain_id = _integer_id(graph.apex_domain_id, "apex id")
    if _integer_id(capture.url_id, "Capture URL id") != _integer_id(url.id, "URL id"):
        raise ValueError("Capture URL identity is inconsistent")
    if _integer_id(url.full_domain_id, "URL full-domain id") != full_domain_id:
        raise ValueError("URL full-domain identity is inconsistent")
    if full_domain_apex_id != apex_domain_id:
        raise ValueError("full-domain apex identity is inconsistent")
    if url.path_digest != path_digest(url.path):
        raise ValueError("URL path digest is inconsistent")
    reconstructed = reconstruct_persisted_url(
        apex_hostname=graph.apex_hostname,
        subdomain=graph.subdomain,
        is_https=url.is_https,
        path=url.path,
    )
    if expected_url is not None and reconstructed != canonical_wire_url(expected_url):
        raise ValueError("Capture belongs to a different URL identity")

    _validate_artifact(
        _required(graph.response_artifact, "response Artifact"),
        graph.response_file_id,
        graph.response_written_bytes,
    )
    if graph.kind == "get":
        if _integer_id(capture.artifact_id, "response Artifact id") != _integer_id(
            graph.response_artifact.id,
            "Artifact id",
        ):
            raise ValueError("response Artifact identity is inconsistent")
    else:
        if _integer_id(capture.response_artifact_id, "response Artifact id") != _integer_id(
            graph.response_artifact.id,
            "Artifact id",
        ):
            raise ValueError("response Artifact identity is inconsistent")
        request_artifact = _required(graph.request_artifact, "request Artifact")
        _validate_artifact(
            request_artifact,
            graph.request_file_id,
            graph.request_written_bytes,
        )
        request_artifact_id = _integer_id(request_artifact.id, "request Artifact id")
        if _integer_id(capture.request_artifact_id, "Capture request Artifact id") != request_artifact_id:
            raise ValueError("request Artifact identity is inconsistent")
        if (
            expected_request_artifact_id is not None
            and request_artifact_id != expected_request_artifact_id
        ):
            raise ValueError("request Artifact does not match the request body")
        request_type_id = _integer_id(
            graph.request_content_type_id,
            "request ContentTypeCode id",
        )
        request_type_name = graph.request_content_type_name
        if (
            _integer_id(url.request_content_type_code, "request Content-Type id")
            != request_type_id
            or not isinstance(request_type_name, str)
            or not request_type_name.strip()
        ):
            raise ValueError("request Content-Type identity is inconsistent")

    response_type_id = _integer_id(
        graph.response_content_type_id,
        "response ContentTypeCode id",
    )
    response_type_name = graph.response_content_type_name
    if (
        _integer_id(capture.content_type_code, "response Content-Type id")
        != response_type_id
        or not isinstance(response_type_name, str)
        or not response_type_name.strip()
    ):
        raise ValueError("response Content-Type identity is inconsistent")
    if capture.proxy_endpoint_id is not None and graph.proxy_id is None:
        raise ValueError("proxy endpoint is missing")
    if graph.proxy_id is not None and _integer_id(
        capture.proxy_endpoint_id,
        "Capture proxy endpoint id",
    ) != _integer_id(graph.proxy_id, "proxy endpoint id"):
        raise ValueError("proxy endpoint identity is inconsistent")
    status = capture.http_status
    if status is not None and (
        isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 599
    ):
        raise ValueError("HTTP status is invalid")
    final_url = capture.final_url_override
    if final_url is not None:
        if (
            not isinstance(final_url, str)
            or canonical_wire_url(final_url) != final_url
            or final_url == reconstructed
        ):
            raise ValueError("final URL override is invalid or redundant")
    return reconstructed


def _validate_artifact(
    artifact: Artifact,
    artifact_file_id: int | None,
    written_bytes: int | None,
) -> None:
    _integer_id(artifact.id, "Artifact id")
    # Decoding proves the locator is within the signed 23/40-bit layout.
    file_id = artifact.file_id
    offset = artifact.offset
    if file_id != _integer_id(
        artifact_file_id,
        "ArtifactFile id",
    ):
        raise ValueError("ArtifactFile identity is inconsistent")
    if not isinstance(artifact.content_key, UUID):
        raise ValueError("Artifact content key is invalid")
    if not isinstance(artifact.content_hash, bytes) or len(artifact.content_hash) != ARTIFACT_HASH_BYTES:
        raise ValueError("Artifact content hash is invalid")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("Artifact offset is invalid")
    size = artifact.size_bytes
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ValueError("Artifact size is invalid")
    if (
        isinstance(written_bytes, bool)
        or not isinstance(written_bytes, int)
        or written_bytes < offset + size
    ):
        raise ValueError("Artifact extends beyond its packfile")


def _required(value: _T | None, label: str) -> _T:
    if value is None:
        raise ValueError(f"{label} is missing")
    return value


def _integer_id(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value


def validate_capture_id(value: object) -> int:
    """Validate the current production Capture-ID layout."""

    capture_id = _integer_id(value, "Capture id")
    parts = unpack_capture_id(capture_id)
    if parts.generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ValueError("Capture uses an unsupported generator slot")
    return capture_id


def _validate_target_second(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("target timestamp must be a non-negative Unix second")
    return value


__all__ = [
    "MAX_CAPTURE_SELECTION_BATCH_SIZE",
    "MAX_GET_CAPTURE_IDENTITY_PROBES",
    "ReplayGraphError",
    "ReplaySelection",
    "ReplayStorageError",
    "capture_selection",
    "capture_selections",
    "capture_second",
    "domain_capture_selections",
    "get_capture_record_page",
    "get_url_rows",
    "latest_get_capture_selections",
    "nearest_get_capture",
    "nearest_post_capture",
    "read_selection_bytes",
    "recent_capture_selections",
    "response_content_type",
    "response_status",
    "validate_capture_id",
]
