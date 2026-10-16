"""Keep one experiment's notes local until its separate controller rewrites them."""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path
import shutil
from tempfile import mkdtemp

from aichiver.authoring.global_notes import (
    GLOBAL_NOTES_FILENAME,
    SHARED_GLOBAL_NOTES_FILENAME,
    GlobalNotesError,
    read_global_notes,
    read_shared_global_notes,
    replace_shared_global_notes,
)


def frozen_notes_turn(
    shared_root: Path, *, draft_root: Path | None = None, resume: bool = False,
):
    baseline = read_shared_global_notes(shared_root)
    prepared: set[Path] = set()
    if draft_root is not None:
        draft_root.mkdir(parents=True, exist_ok=True)
        draft = draft_root / SHARED_GLOBAL_NOTES_FILENAME
        if resume and (draft.exists() or draft.is_symlink()):
            baseline = read_shared_global_notes(draft_root)
        else:
            replace_shared_global_notes(draft_root, baseline)

    @contextmanager
    def turn(
        workspace: Path, *, job_id: int, turn_id: str, preserve_existing: bool = False,
    ) -> Iterator[None]:
        nonlocal baseline
        del job_id
        path = workspace / GLOBAL_NOTES_FILENAME
        if workspace not in prepared:
            if path.exists() or path.is_symlink():
                read_global_notes(path)
                if not (resume or preserve_existing):
                    path.unlink()
            if not path.exists():
                with path.open("x", encoding="utf-8", newline="") as handle:
                    handle.write(baseline)
            prepared.add(workspace)
        primary_error: BaseException | None = None
        try:
            yield
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            try:
                after = read_global_notes(path)
                baseline = after
                if draft_root is not None:
                    replace_shared_global_notes(draft_root, after)
            except (OSError, GlobalNotesError) as exc:
                if primary_error is None:
                    raise
                primary_error.add_note(f"Round notes evidence could not be saved: {exc}")
            finally:
                if draft_root is not None:
                    try:
                        snapshots = draft_root.parent / "turn-candidates"
                        snapshots.mkdir(exist_ok=True)
                        destination = Path(mkdtemp(prefix=f"{turn_id}-", dir=snapshots))
                        shutil.copytree(
                            workspace, destination, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "*.pyo"),
                        )
                    except OSError as exc:
                        if primary_error is None:
                            raise
                        primary_error.add_note(f"Round candidate evidence could not be saved: {exc}")

    return turn
