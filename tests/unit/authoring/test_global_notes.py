from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path

import pytest

from aichiver.infra import durable_fs
from aichiver.authoring import global_notes as notes
from aichiver.authoring.global_notes import (
    GLOBAL_NOTES_FILENAME,
    SHARED_GLOBAL_NOTES_FILENAME,
    GlobalNotesError,
    GlobalNotesConflict,
    GlobalNotesMode,
    finish_global_notes_turn,
    prepare_global_notes_turn,
    read_global_notes,
    read_shared_global_notes,
    replace_shared_global_notes,
)


def _baseline_root(tmp_path: Path, content: str = "# Baseline\n") -> Path:
    root = tmp_path / "knowledge"
    root.mkdir()
    (root / SHARED_GLOBAL_NOTES_FILENAME).write_text(content, encoding="utf-8")
    return root


def _workspace(tmp_path: Path, name: str = "candidate") -> Path:
    workspace = tmp_path / name
    workspace.mkdir()
    return workspace


@pytest.mark.parametrize("content", ["", "完整 UTF-8\r\n" * 200_000])
def test_complete_utf8_has_no_application_size_limit(
    tmp_path: Path, content: str,
) -> None:
    root = _baseline_root(tmp_path)

    assert replace_shared_global_notes(root, content)
    assert read_shared_global_notes(root) == content
    assert (root / SHARED_GLOBAL_NOTES_FILENAME).read_bytes() == content.encode("utf-8")
    assert not replace_shared_global_notes(root, content)


def test_each_turn_starts_from_current_shared_notes(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    workspace = _workspace(tmp_path)
    first = prepare_global_notes_turn(root, workspace)
    first.path.write_text("discarded prior turn\n", encoding="utf-8")
    first.path.chmod(0o400)
    replace_shared_global_notes(root, "new shared baseline\n")

    second = prepare_global_notes_turn(root, workspace)

    assert second.before == "new shared baseline\n"
    assert read_global_notes(second.path) == second.before
    assert second.path.stat().st_mode & 0o200
    assert list(workspace.iterdir()) == [workspace / GLOBAL_NOTES_FILENAME]


def test_auto_replaces_shared_notes_at_turn_end(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turn = prepare_global_notes_turn(root, _workspace(tmp_path))
    turn.path.write_text("Reusable lesson\n", encoding="utf-8")

    assert finish_global_notes_turn(turn) is None

    assert read_shared_global_notes(root) == "Reusable lesson\n"
    assert [path.name for path in root.iterdir()] == [SHARED_GLOBAL_NOTES_FILENAME]


def test_unchanged_turn_does_not_revert_another_turn(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turn = prepare_global_notes_turn(root, _workspace(tmp_path))
    replace_shared_global_notes(root, "Another turn finished\n")

    assert finish_global_notes_turn(turn) is None
    assert read_shared_global_notes(root) == "Another turn finished\n"


def test_manual_approval_preserves_a_concurrent_update_until_reviewed_again(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turn = prepare_global_notes_turn(root, _workspace(tmp_path))
    turn.path.write_text("Reviewed lesson\n", encoding="utf-8")

    review = finish_global_notes_turn(turn, GlobalNotesMode.MANUAL)

    assert review is not None
    assert read_shared_global_notes(root) == "# Baseline\n"
    assert "-# Baseline\n+Reviewed lesson\n" in review.diff
    turn.path.write_text("Later workspace mutation\n", encoding="utf-8")
    replace_shared_global_notes(root, "A concurrent writer\n")
    with pytest.raises(GlobalNotesConflict):
        review.approve()
    assert read_shared_global_notes(root) == "A concurrent writer\n"
    assert review.decision is None
    assert review.conflicted
    assert "-A concurrent writer\n+Reviewed lesson\n" in review.diff
    assert review.approve()
    assert read_shared_global_notes(root) == "Reviewed lesson\n"
    with pytest.raises(GlobalNotesError, match="already decided"):
        review.reject()


def test_parallel_auto_edits_keep_the_losing_candidate_for_manual_review(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turns = [prepare_global_notes_turn(root, _workspace(tmp_path, str(i))) for i in range(2)]
    for i, turn in enumerate(turns):
        turn.path.write_text(f"Lesson {i}\n", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(finish_global_notes_turn, turns))
    assert results.count(None) == 1
    review = next(result for result in results if result is not None)
    assert review.conflicted
    assert review.before == read_shared_global_notes(root)
    assert {review.before, review.after} == {"Lesson 0\n", "Lesson 1\n"}
    review.reject()
    assert read_shared_global_notes(root) == review.before


def test_identical_auto_edits_are_reused_without_a_conflict(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turns = [prepare_global_notes_turn(root, _workspace(tmp_path, str(i))) for i in range(2)]
    for turn in turns:
        turn.path.write_text("Same lesson\n", encoding="utf-8")
    assert all(finish_global_notes_turn(turn) is None for turn in turns)
    assert read_shared_global_notes(root) == "Same lesson\n"


def test_manual_rejection_discards_only_the_edit(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turn = prepare_global_notes_turn(root, _workspace(tmp_path))
    turn.path.write_text("Rejected lesson\n", encoding="utf-8")
    review = finish_global_notes_turn(turn, GlobalNotesMode.MANUAL)
    assert review is not None

    review.reject()

    assert read_shared_global_notes(root) == "# Baseline\n"
    assert review.decision == "rejected"
    with pytest.raises(GlobalNotesError, match="already decided"):
        review.approve()


def test_manual_diff_separates_lines_without_a_final_newline(tmp_path: Path) -> None:
    review = notes.GlobalNotesReview(tmp_path, "old", "new")

    assert "-old\n\\ No newline at end of file\n+new\n" in review.diff
    assert review.diff.endswith("\\ No newline at end of file\n")


def test_invalid_utf8_working_notes_cannot_replace_shared_notes(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    turn = prepare_global_notes_turn(root, _workspace(tmp_path))
    turn.path.write_bytes(b"\xff")

    with pytest.raises(GlobalNotesError, match="UTF-8"):
        finish_global_notes_turn(turn)

    assert read_shared_global_notes(root) == "# Baseline\n"


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo"])
def test_working_notes_must_be_a_regular_file(tmp_path: Path, kind: str) -> None:
    root = _baseline_root(tmp_path)
    turn = prepare_global_notes_turn(root, _workspace(tmp_path))
    turn.path.unlink()
    if kind == "symlink":
        turn.path.symlink_to(root / SHARED_GLOBAL_NOTES_FILENAME)
    elif kind == "directory":
        turn.path.mkdir()
    else:
        os.mkfifo(turn.path)

    with pytest.raises(GlobalNotesError, match="regular"):
        finish_global_notes_turn(turn)

    assert read_shared_global_notes(root) == "# Baseline\n"


def test_replace_failure_keeps_baseline_and_cleans_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _baseline_root(tmp_path)

    def fail_replace(source: Path, target: Path) -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(durable_fs.os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk failure"):
        replace_shared_global_notes(root, "Replacement\n")

    assert read_shared_global_notes(root) == "# Baseline\n"
    assert [path.name for path in root.iterdir()] == [SHARED_GLOBAL_NOTES_FILENAME]


def test_parallel_writes_never_expose_partial_files(tmp_path: Path) -> None:
    root = _baseline_root(tmp_path)
    contents = [str(index) * 100_000 + "\n" for index in range(8)]
    allowed = {"# Baseline\n", *contents}

    def replace_and_read(content: str) -> None:
        replace_shared_global_notes(root, content)
        assert read_shared_global_notes(root) in allowed

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(replace_and_read, contents))

    assert read_shared_global_notes(root) in contents
