from __future__ import annotations

from asyncio import CancelledError
import json
from pathlib import Path

import pytest

from local_experiments.site_ai import global_notes_controller as controller
from local_experiments.site_ai.notes import frozen_notes_turn


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "knowledge"
    root.mkdir()
    root.joinpath("global-notes.md").write_text("# Baseline\n", encoding="utf-8")
    return root


def test_controller_cli_applies_rewritten_baseline(
    capsys,
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    reviewed = tmp_path / "reviewed.md"
    reviewed.write_text("# Reusable lesson\n", encoding="utf-8")

    result = controller.main(
        ["apply", str(reviewed), "--shared-root", str(root)]
    )

    assert result == 0
    assert root.joinpath("global-notes.md").read_text() == "# Reusable lesson\n"
    assert json.loads(capsys.readouterr().out) == {
        "status": "applied",
        "changed": True,
    }


def test_controller_cli_preserves_identical_baseline(capsys, tmp_path: Path) -> None:
    root = _root(tmp_path)
    reviewed = tmp_path / "reviewed.md"
    reviewed.write_text("# Baseline\n", encoding="utf-8")

    result = controller.main(
        ["apply", str(reviewed), "--shared-root", str(root)]
    )

    assert result == 0
    assert root.joinpath("global-notes.md").read_text() == "# Baseline\n"
    assert json.loads(capsys.readouterr().out) == {
        "status": "applied",
        "changed": False,
    }


def test_experiment_freezes_baseline_and_preserves_working_notes_between_turns(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    turn = frozen_notes_turn(root)
    root.joinpath("global-notes.md").write_text("External later baseline\n")

    with turn(workspace, job_id=1, turn_id="first"):
        assert workspace.joinpath("GLOBAL_NOTES.md").read_text() == "# Baseline\n"
        workspace.joinpath("GLOBAL_NOTES.md").write_text("Round-local draft\n")
    with turn(workspace, job_id=1, turn_id="second"):
        assert workspace.joinpath("GLOBAL_NOTES.md").read_text() == "Round-local draft\n"

    assert root.joinpath("global-notes.md").read_text() == "External later baseline\n"


def _round(tmp_path: Path, *, draft: str | None = "Raw round draft\n") -> Path:
    root = tmp_path / "round"
    knowledge = root / "formal-input-baseline" / "scripts" / "site_packages" / "knowledge"
    knowledge.mkdir(parents=True)
    knowledge.joinpath("global-notes.md").write_text("Old reusable lesson\r\n", newline="")
    if draft is not None:
        root.joinpath("notes").mkdir()
        root.joinpath("notes", "global-notes.md").write_text(draft, newline="")
    return root


def test_controller_sees_full_round_and_rewrites_beyond_the_raw_draft(tmp_path: Path) -> None:
    shared = _root(tmp_path)
    round_root = _round(tmp_path, draft="Long raw evidence " + "x" * 200_000 + "\n")
    review = controller.prepare_controller_review(
        round_root=round_root, repo_root=tmp_path,
        workspace=tmp_path / "controller",
    )
    rewritten = "Reusable corrected lesson\n"

    def control(inputs: controller.ControllerReview) -> str:
        assert str(round_root) in inputs.prompt
        assert str(tmp_path / "src") in inputs.prompt
        assert str(tmp_path / "docs") in inputs.prompt
        for evidence in ("agent-audit", "candidate code", "validation", "evaluator", "tool calls", "all turn prompts"):
            assert evidence in inputs.prompt
        assert inputs.workspace.joinpath("notes-draft.md").read_bytes() == round_root.joinpath("notes", "global-notes.md").read_bytes()
        assert inputs.workspace.joinpath("notes-before.md").read_bytes() == b"Old reusable lesson\r\n"
        assert "+Long raw evidence " in inputs.workspace.joinpath("notes.diff").read_text()
        return rewritten

    assert controller.rewrite_next_baseline(review, controller=control, shared_root=shared)
    assert shared.joinpath("global-notes.md").read_text() == rewritten
    assert review.reviewed_path.read_text() == rewritten
    assert round_root.joinpath("notes", "global-notes.md").read_text().startswith("Long raw evidence ")


@pytest.mark.parametrize("error_type", [RuntimeError, CancelledError])
def test_interrupted_turn_keeps_complete_draft_for_the_controller(tmp_path: Path, error_type) -> None:
    root = _root(tmp_path)
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    draft_root = tmp_path / "round" / "notes"
    turn = frozen_notes_turn(root, draft_root=draft_root)

    with pytest.raises(error_type, match="model failed"):
        with turn(workspace, job_id=1, turn_id="failed"):
            workspace.joinpath("GLOBAL_NOTES.md").write_text("Useful draft before failure\r\n", newline="")
            raise error_type("model failed")

    assert draft_root.joinpath("global-notes.md").read_bytes() == b"Useful draft before failure\r\n"
    assert root.joinpath("global-notes.md").read_text() == "# Baseline\n"


def test_controller_can_review_a_round_without_a_generated_notes_draft(tmp_path: Path) -> None:
    review = controller.prepare_controller_review(
        round_root=_round(tmp_path, draft=None), repo_root=tmp_path,
        workspace=tmp_path / "controller",
    )

    assert review.workspace.joinpath("notes.diff").read_text() == ""
    assert review.workspace.joinpath("notes-draft.md").read_bytes() == b"Old reusable lesson\r\n"


def test_controller_failure_cannot_publish_the_generator_draft(tmp_path: Path) -> None:
    shared = _root(tmp_path)
    review = controller.prepare_controller_review(
        round_root=_round(tmp_path), repo_root=tmp_path,
        workspace=tmp_path / "controller",
    )

    def fail(_inputs: controller.ControllerReview) -> str:
        raise RuntimeError("controller did not complete")

    with pytest.raises(RuntimeError, match="did not complete"):
        controller.rewrite_next_baseline(review, controller=fail, shared_root=shared)

    assert shared.joinpath("global-notes.md").read_text() == "# Baseline\n"
