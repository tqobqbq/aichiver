from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.orm import Session

from aichiver.api.pagination import CursorError, cursor_int, cursor_text
from aichiver.archive.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selections,
)

CAPTURE_GRAPH_UNAVAILABLE = "archive capture graph unavailable"


def archive_page_position(
    key: dict[str, object], *, minimum: int, maximum: int,
) -> tuple[int, str]:
    kind = cursor_text(key, "kind", maximum=4)
    if kind not in ("get", "post"):
        raise CursorError("The cursor has an invalid archive kind. Reload the list from the first page.")
    return cursor_int(key, "id", minimum=minimum, maximum=maximum), kind


def verified_capture_page(
    db: Session, *, kind: str, expected: list[tuple[int, int]]
) -> list[ReplaySelection]:
    """Verify a bounded page against the identities selected by its SQL query."""
    try:
        selections = capture_selections(
            db, capture_kind=kind, capture_ids=[capture_id for capture_id, _ in expected]
        )
        for (_capture_id, url_id), selection in zip(expected, selections, strict=True):
            if selection.url.id != url_id:
                raise ReplayGraphError("Capture belongs to a different URL identity")
        return selections
    except (ReplayGraphError, TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=503, detail=CAPTURE_GRAPH_UNAVAILABLE) from exc
