"""Independent AUTO/MANUAL authoring notes and one atomic shared-file writer."""

from __future__ import annotations

import difflib
import os
import stat
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Lock

from aichiver.infra.durable_fs import atomic_replace_bytes

GLOBAL_NOTES_FILENAME = "GLOBAL_NOTES.md"
SHARED_GLOBAL_NOTES_FILENAME = "global-notes.md"
_WRITE_LOCK = Lock()


class GlobalNotesError(ValueError):
    """Notes must be a regular UTF-8 text file."""


class GlobalNotesConflict(GlobalNotesError):
    def __init__(self, current: str) -> None:
        super().__init__("Global notes changed; review the refreshed diff before approving")
        self.current = current


class GlobalNotesMode(StrEnum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"


@dataclass(frozen=True, slots=True)
class GlobalNotesTurn:
    shared_root: Path
    path: Path
    before: str


@dataclass(slots=True)
class GlobalNotesReview:
    """One pending text edit, independent of package review and validation."""

    shared_root: Path
    before: str
    after: str
    decision: str | None = None
    conflicted: bool = False
    revision: int = 0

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

    def approve(self) -> bool:
        self._require_pending()
        try:
            changed = replace_shared_global_notes(self.shared_root, self.after, expected=self.before)
        except GlobalNotesConflict as exc:
            self.before = exc.current
            self.conflicted = True
            self.revision += 1
            raise
        self.decision = "approved"
        return changed

    def reject(self) -> None:
        self._require_pending()
        self.decision = "rejected"

    def _require_pending(self) -> None:
        if self.decision is not None:
            raise GlobalNotesError("global notes review is already decided")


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
) -> GlobalNotesReview | None:
    """Apply an uncontested AUTO edit; retain concurrent edits for review."""

    mode = GlobalNotesMode(mode)
    after = read_global_notes(turn.path)
    if after == turn.before:
        return None
    if mode is GlobalNotesMode.AUTO:
        try:
            replace_shared_global_notes(turn.shared_root, after, expected=turn.before)
            return None
        except GlobalNotesConflict as exc:
            return GlobalNotesReview(turn.shared_root, exc.current, after, conflicted=True)
    return GlobalNotesReview(turn.shared_root, turn.before, after)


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
    "GlobalNotesError",
    "GlobalNotesConflict",
    "GlobalNotesMode",
    "GlobalNotesReview",
    "GlobalNotesTurn",
    "finish_global_notes_turn",
    "prepare_global_notes_turn",
    "read_global_notes",
    "read_shared_global_notes",
    "replace_shared_global_notes",
]
