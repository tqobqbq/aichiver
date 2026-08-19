"""Apex-scoped database and authoring-knowledge query handlers."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from aichiver.artifact_identity import ARTIFACT_HASH_BYTES
from aichiver.capture.base import is_html_content_type
from aichiver.capture_identity import (
    capture_duration,
    capture_finished_at,
    capture_id_wire,
)
from aichiver.db.models import FullDomain, GetCapture, GetUrl, GetUrlState
from aichiver.replay import capture_lookup
from aichiver.replay.capture_lookup import ReplaySelection
from aichiver.replay.render_interpretation import (
    _decode_with_charset_detection,
    is_textual_content_type,
)
from aichiver.site_ai.authoring.review.forbidden_terms import (
    candidate_knowledge_forbidden_terms,
)
import aichiver.site_ai.authoring.tools.capture_structure as _capture_structure
from aichiver.site_ai.authoring.tools.query_validation import _bounded_int, _required_int
from aichiver.url_identity import reconstruct_persisted_url


def _query_apex_urls(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetUrl, GetUrlState, FullDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .order_by(GetUrl.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    total = (
        context.db.query(GetUrl)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )
    return {
        "status": "ok",
        "items": [
            {
                "url_id": row.id,
                "url": _persisted_url(context, row, full_domain),
                "score": state.score,
                "topic_score": state.topic_score,
                "uncertainty": state.uncertainty,
                "score_version": state.score_version,
                "last_processing_attempted_at": (
                    state.last_processing_attempted_at.isoformat()
                    if state.last_processing_attempted_at is not None
                    else None
                ),
                "last_processing_success_at": (
                    state.last_processing_success_at.isoformat()
                    if state.last_processing_success_at is not None
                    else None
                ),
                "last_processing_error_kind": (
                    str(state.last_processing_error_kind)
                    if state.last_processing_error_kind is not None
                    else None
                ),
                "processing_consecutive_failures": (
                    state.processing_consecutive_failures
                ),
                "last_fetch_attempted_at": (
                    state.last_fetch_attempted_at.isoformat()
                    if state.last_fetch_attempted_at is not None
                    else None
                ),
                "last_fetch_success_at": (
                    state.last_fetch_success_at.isoformat()
                    if state.last_fetch_success_at is not None
                    else None
                ),
                "last_fetch_error_kind": (
                    str(state.last_fetch_error_kind)
                    if state.last_fetch_error_kind is not None
                    else None
                ),
                "last_http_status": state.last_http_status,
                "last_complete_get_capture": (
                    {
                        "kind": "get",
                        "id": capture_id_wire(state.last_complete_get_capture_id),
                    }
                    if state.last_complete_get_capture_id is not None
                    else None
                ),
                "suppression_reason": state.suppression_reason,
            }
            for row, state, full_domain in rows
        ],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


def _count_apex_evidence(context: Any) -> dict[str, object]:
    url_count = (
        context.db.query(GetUrl)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )
    capture_count = (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .count()
    )
    successful_capture_count = (
        context.db.query(GetCapture)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
        )
        .count()
    )
    artifact_count = (
        context.db.query(GetCapture.artifact_id)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id)
        .distinct()
        .count()
    )
    return {
        "status": "ok",
        "apex_domain": context.apex_hostname,
        "url_count": url_count,
        "capture_count": capture_count,
        "successful_capture_count": successful_capture_count,
        "artifact_count": artifact_count,
    }


def _query_captures(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    selections = _apex_capture_page(
        context,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_id": selection.capture.id,
                "url": selection.capture.final_url_override
                or selection.original_url,
                "http_status": selection.capture.http_status,
                "content_type": selection.response_content_type,
                "artifact_id": selection.artifact.id,
                "artifact_size_bytes": selection.artifact.size_bytes,
                "started_at": (
                    capture_finished_at(int(selection.capture.id))
                    - capture_duration(int(selection.capture.id))
                ).isoformat(),
                "finished_at": capture_finished_at(
                    int(selection.capture.id)
                ).isoformat(),
            }
            for selection in selections
        ],
        "limit": limit,
        "offset": offset,
    }


def _query_artifacts(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    selections = _apex_capture_page(
        context,
        limit=limit,
        offset=offset,
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_kind": "get",
                "capture_id": selection.capture.id,
                "url": selection.capture.final_url_override
                or selection.original_url,
                "artifact_id": selection.artifact.id,
                "storage_path": selection.artifact.storage_path,
                "size_bytes": selection.artifact.size_bytes,
                "content_hash": _content_hash_hex(selection.artifact.content_hash),
            }
            for selection in selections
        ],
        "limit": limit,
        "offset": offset,
    }


def _fetch_capture_summary(
    context: Any,
    arguments: dict[str, object],
) -> dict[str, object]:
    capture_id = _required_int(
        arguments.get("get_capture_id"),
        "get_capture_id",
    )
    selection = capture_lookup.capture_selection(
        context.db,
        capture_kind="get",
        capture_id=capture_id,
    )
    if selection is None or not _selection_belongs_to_apex(context, selection):
        return {
            "status": "not_found",
            "capture_kind": "get",
            "capture_id": capture_id,
        }
    if context.storage is None:
        return {
            "status": "unavailable",
            "reason": "artifact_storage_not_configured",
            "capture_kind": "get",
            "capture_id": capture_id,
        }
    capture = selection.capture
    content_type = selection.response_content_type
    original_url = selection.original_url
    finished_at = capture_finished_at(int(capture.id))
    summary: dict[str, object] = {
        "status": "ok",
        "capture_kind": "get",
        "capture_id": capture.id,
        "url": capture.final_url_override or original_url,
        "http_status": capture.http_status,
        "content_type": content_type,
        "artifact_id": selection.artifact.id,
        "artifact_size_bytes": selection.artifact.size_bytes,
        "started_at": (finished_at - capture_duration(int(capture.id))).isoformat(),
        "finished_at": finished_at.isoformat(),
    }
    raw = capture_lookup.read_selection_bytes(selection)
    artifact_summary: dict[str, object] = {
        "available": True,
        "storage_representation": "bytes",
        "size_bytes": len(raw),
        "text_available": False,
        "interpretation": "binary",
    }
    if is_textual_content_type(content_type):
        decoded, decoded_ok, _ = _decode_with_charset_detection(
            raw,
            content_type=content_type,
        )
        if decoded_ok and decoded is not None:
            artifact_summary.update(
                {
                    "text_available": True,
                    "interpretation": (
                        "html" if is_html_content_type(content_type) else "text"
                    ),
                    "text_chars": len(decoded),
                    "preview": " ".join(decoded.split())[:400],
                }
            )
            if is_html_content_type(content_type):
                artifact_summary["html_structure"] = (
                    _capture_structure.capture_structure_summary(
                        decoded,
                        base_url=str(capture.final_url_override or original_url),
                    )
                )
        else:
            artifact_summary["interpretation"] = "text_decode_failed"
    summary["artifact_summary"] = artifact_summary
    return summary


def _apex_capture_page(
    context: Any,
    *,
    limit: int,
    offset: int,
) -> list[ReplaySelection]:
    capture_ids = [
        int(capture_id)
        for (capture_id,) in (
            context.db.query(GetCapture.id)
            .join(GetUrl, GetUrl.id == GetCapture.url_id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .filter(FullDomain.apex_domain_id == int(context.apex_domain_id))
            .order_by(GetCapture.id.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )
    ]
    if not capture_ids:
        return []
    selections = capture_lookup.capture_selections(
        context.db,
        capture_kind="get",
        capture_ids=capture_ids,
    )
    full_domain_ids = {int(selection.url.full_domain_id) for selection in selections}
    owned_full_domain_ids = {
        int(full_domain_id)
        for (full_domain_id,) in (
            context.db.query(FullDomain.id)
            .filter(
                FullDomain.id.in_(full_domain_ids),
                FullDomain.apex_domain_id == int(context.apex_domain_id),
            )
            .limit(limit)
            .all()
        )
    }
    if owned_full_domain_ids != full_domain_ids:
        raise capture_lookup.ReplayGraphError(
            "a Capture changed apex ownership during verification"
        )
    return selections


def _selection_belongs_to_apex(
    context: Any,
    selection: ReplaySelection,
) -> bool:
    return (
        context.db.query(FullDomain.id)
        .filter(
            FullDomain.id == int(selection.url.full_domain_id),
            FullDomain.apex_domain_id == int(context.apex_domain_id),
        )
        .limit(1)
        .first()
        is not None
    )


def _persisted_url(context: Any, url: GetUrl, full_domain: FullDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(context.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )


def _read_notes(context: Any) -> dict[str, object]:
    """Return the approved knowledge entrypoint."""

    from aichiver.site_ai.authoring.review.assets import read_global_knowledge

    return {
        "status": "ok",
        "knowledge_index": read_global_knowledge(
            "index.md",
            approved_snapshot=getattr(context, "approved_knowledge_snapshot", None),
        ),
    }


def _list_knowledge(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    from aichiver.site_ai.authoring.review.assets import list_global_knowledge
    from aichiver.site_ai.authoring.review.snapshots import (
        current_session_candidate_paths,
    )

    scope = str(arguments.get("scope") or "approved").strip().lower()
    prefix = str(arguments.get("prefix") or "").strip()
    if scope not in {"approved", "candidate", "all"}:
        return {
            "status": "error",
            "error": "invalid_knowledge_scope",
            "message": "knowledge scope must be approved, candidate, or all",
        }
    limit = _bounded_int(arguments.get("limit"), default=50, minimum=1, maximum=200)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    try:
        rows = list_global_knowledge(
            scope=scope,
            candidate_apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            prefix=prefix,
            approved_snapshot=getattr(context, "approved_knowledge_snapshot", None),
        )
        visible_candidates = (
            current_session_candidate_paths(
                apex_domain_id=int(context.apex_domain_id),
                candidate_scope_id=getattr(
                    context,
                    "candidate_knowledge_scope_id",
                    None,
                ),
                baseline=getattr(context, "candidate_knowledge_baseline", None),
            )
            if scope in {"candidate", "all"}
            else frozenset()
        )
        rows = [
            row
            for row in rows
            if row.get("scope") != "candidate"
            or str(row.get("path") or "") in visible_candidates
        ]
    except ValueError as exc:
        return {
            "status": "error",
            "error": "invalid_knowledge_request",
            "message": str(exc),
        }
    return {
        "status": "ok",
        "scope": scope,
        "prefix": prefix,
        "items": rows[offset : offset + limit],
        "limit": limit,
        "offset": offset,
        "total": len(rows),
    }


def _read_knowledge(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    from aichiver.site_ai.authoring.review.assets import read_global_knowledge
    from aichiver.site_ai.authoring.review.snapshots import (
        current_session_candidate_paths,
    )

    path = str(arguments.get("path") or "index.md").strip()
    try:
        normalized_path = PurePosixPath(path).as_posix()
        if PurePosixPath(normalized_path).parts[:1] == (
            "candidate",
        ) and normalized_path not in current_session_candidate_paths(
            apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            baseline=getattr(context, "candidate_knowledge_baseline", None),
        ):
            return {
                "status": "error",
                "error": "knowledge_not_found",
                "message": "candidate topic is unavailable in this session",
            }
        offset = int(arguments.get("offset") or 0)
        max_chars = int(arguments.get("max_chars") or 12_000)
        payload = read_global_knowledge(
            path,
            offset=offset,
            max_chars=max_chars,
            candidate_apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            approved_snapshot=getattr(context, "approved_knowledge_snapshot", None),
        )
    except (TypeError, ValueError) as exc:
        return {
            "status": "error",
            "error": "invalid_knowledge_request",
            "message": str(exc)[:300],
        }
    return {"status": "ok", **payload}


def _update_notes(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    """Replace one apex-private candidate topic within bounded host quotas."""

    from aichiver.site_ai.authoring.review.assets import write_candidate_knowledge
    from aichiver.site_ai.authoring.review.budgets import (
        CandidateKnowledgeBudgetError,
        CandidateKnowledgeNoiseError,
    )

    content = arguments.get("content")
    if not isinstance(content, str) or not content.strip():
        return {"status": "error", "error": "content_required"}
    raw_path = arguments.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return {"status": "error", "error": "path_required"}
    relative = raw_path.strip()
    encoded = content.encode("utf-8")
    try:
        write_candidate_knowledge(
            relative,
            content,
            apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=getattr(context, "candidate_knowledge_scope_id", None),
            forbidden_terms=candidate_knowledge_forbidden_terms(context),
        )
    except CandidateKnowledgeNoiseError as exc:
        return {
            "status": "error",
            "error": "candidate_knowledge_noise",
            "issues": list(exc.issues),
            "message": str(exc)[:300],
        }
    except CandidateKnowledgeBudgetError as exc:
        return {
            "status": "error",
            "error": "candidate_knowledge_budget",
            "message": str(exc)[:300],
        }
    except ValueError as exc:
        return {
            "status": "error",
            "error": "invalid_knowledge_path",
            "message": str(exc)[:300],
        }
    return {
        "status": "ok",
        "asset": "candidate_knowledge",
        "path": relative,
        "bytes": len(encoded),
    }


def _content_hash_hex(value: object) -> str:
    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )
