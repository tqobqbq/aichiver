from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.orm import Session

from aichiver.archive import queries as archive_queries
from aichiver.archive.replay.capture_lookup import ReplayGraphError, ReplaySelection, capture_selections


CAPTURE_GRAPH_UNAVAILABLE = "archive capture graph unavailable"


def capture_graph_http_error(_exc: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=CAPTURE_GRAPH_UNAVAILABLE)


def verified_capture_page(
    db: Session, *, kind: str, expected: list[tuple[int, set[int], str | None]]
) -> list[ReplaySelection]:
    """Verify a bounded page against the identities selected by its SQL query."""
    try:
        selections = capture_selections(
            db, capture_kind=kind, capture_ids=[capture_id for capture_id, _, _ in expected]
        )
        for (_capture_id, url_ids, original_url), selection in zip(expected, selections, strict=True):
            archive_queries.validate_archive_selection(
                selection, url_ids=url_ids,
                original_url=original_url,
            )
        return selections
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise capture_graph_http_error(exc) from exc
