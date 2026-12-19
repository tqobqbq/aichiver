"""Independent AUTO/MANUAL authoring notes and one atomic shared-file writer."""

from __future__ import annotations

import difflib
import os
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from aichiver.infra.durable_fs import atomic_replace_bytes

if TYPE_CHECKING:
    from migagent import Runner

GLOBAL_NOTES_FILENAME = "GLOBAL_NOTES.md"
SHARED_GLOBAL_NOTES_FILENAME = "global-notes.md"
_WRITE_LOCK = Lock()


class GlobalNotesError(ValueError):
    """Notes must be a regular UTF-8 text file."""


class GlobalNotesConflict(GlobalNotesError):
    def __init__(self, current: str) -> None:
        super().__init__("Global notes changed; review the refreshed diff before approving")
        self.current = current


class GlobalNotesReviewStale(GlobalNotesError):
    """The operator decided a superseded review diff."""


class GlobalNotesMode(StrEnum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"


@dataclass(frozen=True, slots=True)
class GlobalNotesTurn:
    shared_root: Path
    path: Path
    before: str


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _observed_text(path: Path) -> str | None:
    """Missing evidence or an unavailable shared file must not prevent rejection."""
    try:
        return read_global_notes(path)
    except (OSError, GlobalNotesError):
        return None


@dataclass(slots=True)
class GlobalNotesAudit:
    """Keep the original proposal even when a conflict changes the review baseline."""

    runner: Runner
    run_id: str
    job_id: int
    turn_id: str
    _edit: dict[str, Any] = field(init=False, repr=False)

    def capture(self, review: GlobalNotesReview, mode: GlobalNotesMode) -> None:
        evidence = _observed_text(self.runner.artifact_dir(self.run_id, "evidence") / "global-notes.md")
        self._edit = {
            "job_id": self.job_id, "run_id": self.run_id, "turn_id": self.turn_id, "mode": mode,
            "before": review.before, "before_sha256": _digest(review.before),
            "after": review.after, "after_sha256": _digest(review.after),
            "diff": review.diff,
            "evidence": {"path": "evidence/global-notes.md", "sha256": _digest(evidence)} if evidence else None,
            "history": [],
        }

    def record(
        self, action: str, review: GlobalNotesReview, shared: str | None = None, *, changed: bool = False,
    ) -> None:
        if shared is None:
            shared = _observed_text(review.shared_root / SHARED_GLOBAL_NOTES_FILENAME)
        entry = {
            "at": datetime.now(UTC).isoformat(), "action": action, "revision": review.revision,
            "changed": changed, "shared_sha256": _digest(shared) if shared is not None else None,
        }
        if shared is not None and shared not in (self._edit["before"], self._edit["after"]):
            entry["shared"] = shared
        self._edit["history"].append(entry)
        self.runner.save_artifact(self.run_id, "global-notes-change.json", self._edit)


@dataclass(slots=True)
class GlobalNotesReview:
    """One pending text edit, independent of package review and validation."""

    shared_root: Path
    before: str
    after: str
    conflicted: bool = False
    revision: int = 0
    audit: GlobalNotesAudit | None = None

    @property
    def diff(self) -> str:
        return "".join(
            line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
            for line in difflib.unified_diff(
                self.before.splitlines(keepends=True),
                self.after.splitlines(keepends=True),
                fromfile=SHARED_GLOBAL_NOTES_FILENAME,
                tofile=GLOBAL_NOTES_FILENAME,
            )
        )

    def approve(self, *, automatic: bool = False) -> bool:
        try:
            changed = replace_shared_global_notes(self.shared_root, self.after, expected=self.before)
        except GlobalNotesConflict as exc:
            self.before = exc.current
            self.conflicted = True
            if not automatic:
                self.revision += 1
            if self.audit:
                self.audit.record("conflict", self, exc.current)
            raise
        except (OSError, GlobalNotesError):
            if self.audit:
                self.audit.record("write_failed", self)
            raise
        if self.audit:
            self.audit.record("auto" if automatic else "approved", self, self.after, changed=changed)
        return changed

    def reject(self) -> None:
        if self.audit:
            self.audit.record("rejected", self)


def prepare_global_notes_turn(
    shared_root: str | os.PathLike[str],
    workspace: str | os.PathLike[str],
    *,
    preserve_existing: bool = False,
) -> GlobalNotesTurn:
    """Prepare the working copy from the current shared baseline.

    A normal turn starts from the approved baseline.  A resumed turn may have
    been interrupted after the model edited ``GLOBAL_NOTES.md``; preserving
    that regular file lets the model continue its own notes work and lets the
    normal finish/review path account for the complete edit.
    """

    root = Path(shared_root)
    path = Path(workspace) / GLOBAL_NOTES_FILENAME
    before = read_shared_global_notes(root)
    if not preserve_existing or not path.exists():
        atomic_replace_bytes(path, before.encode("utf-8"), mode=0o600)
    return GlobalNotesTurn(shared_root=root, path=path, before=before)


def finish_global_notes_turn(
    turn: GlobalNotesTurn,
    mode: GlobalNotesMode = GlobalNotesMode.AUTO,
    *,
    audit: GlobalNotesAudit | None = None,
) -> GlobalNotesReview | None:
    """Apply an uncontested AUTO edit; retain concurrent edits for review."""

    mode = GlobalNotesMode(mode)
    after = read_global_notes(turn.path)
    if after == turn.before:
        return None
    review = GlobalNotesReview(turn.shared_root, turn.before, after, audit=audit)
    if audit:
        audit.capture(review, mode)
    if mode is GlobalNotesMode.MANUAL:
        if audit:
            audit.record("pending", review)
        return review
    try:
        review.approve(automatic=True)
    except GlobalNotesConflict:
        return review
    return None


def read_global_notes(path: str | os.PathLike[str]) -> str:
    # The model writes the working copy (its process tree has exited): refuse
    # a link, which would import another file, and a FIFO, which would block.
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise GlobalNotesError("global notes file must be regular")
    try:
        return Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GlobalNotesError("global notes must be UTF-8") from exc


def read_shared_global_notes(shared_root: str | os.PathLike[str]) -> str:
    return read_global_notes(Path(shared_root) / SHARED_GLOBAL_NOTES_FILENAME)


def replace_shared_global_notes(
    shared_root: str | os.PathLike[str], content: str, *, expected: str | None = None,
) -> bool:
    """Serialize the short compare/write operation, never the authoring turn."""

    target = Path(shared_root) / SHARED_GLOBAL_NOTES_FILENAME
    with _WRITE_LOCK:
        current = read_global_notes(target) if target.exists() else None
        if current == content:
            return False
        if expected is not None and current != expected:
            raise GlobalNotesConflict(current or "")
        atomic_replace_bytes(target, content.encode("utf-8"))
        return True


__all__ = [
    "GLOBAL_NOTES_FILENAME",
    "SHARED_GLOBAL_NOTES_FILENAME",
    "GlobalNotesAudit",
    "GlobalNotesError",
    "GlobalNotesConflict",
    "GlobalNotesMode",
    "GlobalNotesReview",
    "GlobalNotesReviewStale",
    "GlobalNotesTurn",
    "finish_global_notes_turn",
    "prepare_global_notes_turn",
    "read_global_notes",
    "read_shared_global_notes",
    "replace_shared_global_notes",
]
