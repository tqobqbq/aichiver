"""Bounded SQL queries used by replay selection."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice
from uuid import UUID

from sqlalchemy import and_, column, select, true, union_all, values
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from aichiver.artifact_identity import artifact_content_key
from aichiver.capture_identity import capture_second_boundary
from aichiver.db.models import ApexDomain, Artifact, FullDomain, GetCapture, GetUrl, PostCapture
from aichiver.scheduler.domain_identity import extract_domain_parts
from aichiver.storage.shared import find_get_url_by_identity
from aichiver.time import PROJECT_EPOCH_UTC, PROJECT_SECOND_HORIZON_UTC, unix_seconds
from aichiver.url_identity import canonical_wire_url, path_digest, persisted_url_identity

from .graph import _get_graphs, _selection_from_graph
from .models import (
    MAX_GET_CAPTURE_IDENTITY_PROBES,
    ReplayGraphError,
    ReplaySelection,
)
from .validation import _validate_target_second, validate_capture_id

_PROJECT_EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)
_PROJECT_HORIZON_UNIX_SECOND = unix_seconds(PROJECT_SECOND_HORIZON_UTC)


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
