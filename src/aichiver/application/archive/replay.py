from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.replay import capture_lookup


class ArchiveReplayService:
    """Read and verify one archived capture payload."""

    def render_capture(
        self,
        db: Session,
        *,
        capture_kind: str,
        capture_id: int,
    ) -> str:
        kind = str(capture_kind).strip().lower()
        if kind not in {"get", "post"}:
            raise ValueError("capture_kind must be get or post")

        try:
            selection = capture_lookup.capture_selection(
                db,
                capture_kind=kind,
                capture_id=capture_id,
            )
        except capture_lookup.ReplayGraphError as exc:
            raise LookupError(
                f"archive capture graph is incomplete: {kind}:{capture_id}"
            ) from exc
        if selection is None:
            raise LookupError(f"archive capture not found: {kind}:{capture_id}")
        return capture_lookup.read_selection_bytes(selection).decode(
            "utf-8",
            errors="replace",
        )


__all__ = ["ArchiveReplayService"]
