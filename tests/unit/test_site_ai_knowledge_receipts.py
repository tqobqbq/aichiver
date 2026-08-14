from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import review_site_ai_candidate_knowledge as review_cli
from webarchiver.site_ai import knowledge_review, review_assets


_CANDIDATE_SCOPE_ID = "job-test"


def _promotion_argv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], Path, str, str]:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    candidate_path = "candidate/site-types/forums/receipt.md"
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=19,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    review_assets.write_candidate_knowledge(
        candidate_path,
        "Verify stable ordering before recording durable progress.",
        apex_domain_id=19,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )
    candidate_sha256 = review_assets.candidate_knowledge_snapshot(
        apex_domain_id=19,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
    )[candidate_path]
    snapshot = tmp_path / "round-r19" / "candidate-knowledge-review"
    summary = knowledge_review.capture_candidate_review_snapshot(
        snapshot,
        apex_domain_id=19,
        candidate_scope_id=_CANDIDATE_SCOPE_ID,
        candidate_baseline=baseline,
    )
    reviewed_content = "Review ordering before recording durable progress.\n"
    reviewed = tmp_path / "reviewed.md"
    reviewed.write_text(reviewed_content, encoding="utf-8")
    approved_path = "site-types/forums/receipt.md"
    return (
        [
            "promote",
            "--manifest",
            str(snapshot / "manifest.json"),
            "--expected-snapshot-sha256",
            str(summary["snapshot_sha256"]),
            "--candidate-path",
            candidate_path,
            "--expected-candidate-sha256",
            candidate_sha256,
            "--approved-path",
            approved_path,
            "--reviewed-file",
            str(reviewed),
            "--expected-approved-sha256",
            "absent",
            "--confirm-reviewed-generic",
        ],
        snapshot,
        approved_path,
        reviewed_content,
    )


def test_receipt_finalization_failure_is_explicit_and_retry_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, snapshot, approved_path, reviewed_content = _promotion_argv(
        tmp_path,
        monkeypatch,
    )
    original_finalize = review_cli._ReceiptStore.finalize

    with patch.object(
        review_cli._ReceiptStore,
        "finalize",
        side_effect=OSError("injected final receipt failure"),
    ):
        first_code = review_cli.main(argv)
    first = json.loads(capsys.readouterr().out)

    assert first_code == 3
    assert first["status"] == "committed_receipt_pending"
    assert first["retry_safe"] is True
    assert Path(first["receipt_pending"]).is_file()
    assert review_assets.approved_knowledge_sha256(approved_path) == hashlib.sha256(
        reviewed_content.encode("utf-8")
    ).hexdigest()
    assert not [
        path
        for path in (snapshot / "promotion-receipts").glob("*.json")
        if not path.name.endswith(".pending.json")
    ]

    with patch.object(review_cli._ReceiptStore, "finalize", original_finalize):
        second_code = review_cli.main(argv)
    second = json.loads(capsys.readouterr().out)

    assert second_code == 0
    assert second["status"] == "promoted"
    assert second["receipt_recovered"] is True
    assert Path(second["receipt"]).is_file()
    assert not Path(first["receipt_pending"]).exists()


def test_existing_final_receipt_makes_the_command_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, _snapshot, approved_path, _content = _promotion_argv(tmp_path, monkeypatch)

    assert review_cli.main(argv) == 0
    first = json.loads(capsys.readouterr().out)
    assert review_cli.main(argv) == 0
    second = json.loads(capsys.readouterr().out)

    assert first == second
    assert review_assets.approved_knowledge_sha256(approved_path) == first[
        "approved_sha256"
    ]


@pytest.mark.parametrize("symlink_kind", ["receipt-directory", "manifest-parent"])
def test_symlinked_receipt_paths_fail_before_approved_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    symlink_kind: str,
) -> None:
    argv, snapshot, approved_path, _content = _promotion_argv(tmp_path, monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    if symlink_kind == "receipt-directory":
        (snapshot / "promotion-receipts").symlink_to(
            outside,
            target_is_directory=True,
        )
    else:
        alias = tmp_path / "round-alias"
        alias.symlink_to(snapshot.parent, target_is_directory=True)
        manifest_index = argv.index("--manifest") + 1
        argv[manifest_index] = str(alias / snapshot.name / "manifest.json")

    exit_code = review_cli.main(argv)
    output = json.loads(capsys.readouterr().out)

    assert exit_code == 2
    assert output["status"] == "error"
    assert review_assets.approved_knowledge_sha256(approved_path) == "absent"
    assert list(outside.iterdir()) == []


def test_pending_publication_failure_never_runs_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, _snapshot, approved_path, _content = _promotion_argv(tmp_path, monkeypatch)

    with patch.object(
        review_cli._ReceiptStore,
        "reserve",
        side_effect=OSError("injected pending fsync failure"),
    ):
        exit_code = review_cli.main(argv)
    output = json.loads(capsys.readouterr().out)

    assert exit_code == 2
    assert output["message"] == "injected pending fsync failure"
    assert review_assets.approved_knowledge_sha256(approved_path) == "absent"


def test_published_pending_with_failed_directory_sync_is_reused_before_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, snapshot, approved_path, reviewed_content = _promotion_argv(
        tmp_path,
        monkeypatch,
    )
    identity = review_cli._promotion_identity(
        snapshot_sha256=argv[argv.index("--expected-snapshot-sha256") + 1],
        candidate_path=argv[argv.index("--candidate-path") + 1],
        candidate_sha256=argv[argv.index("--expected-candidate-sha256") + 1],
        approved_path=approved_path,
        previous_approved_sha256="absent",
        reviewed_content=reviewed_content,
    )
    receipt_id = review_cli._receipt_id(identity)

    with review_cli._ReceiptStore(snapshot / "manifest.json") as store:
        original_fsync = review_cli.os.fsync

        def fail_receipt_directory(descriptor: int) -> None:
            if descriptor == store.directory_descriptor:
                raise OSError("injected receipt directory fsync failure")
            original_fsync(descriptor)

        with patch.object(review_cli.os, "fsync", side_effect=fail_receipt_directory):
            with pytest.raises(OSError, match="directory fsync"):
                store.reserve(receipt_id, identity)

    assert review_assets.approved_knowledge_sha256(approved_path) == "absent"
    assert (snapshot / "promotion-receipts" / f"{receipt_id}.pending.json").is_file()

    assert review_cli.main(argv) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "promoted"
    assert output["receipt_recovered"] is False


def test_pending_receipt_reports_non_retryable_third_state_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv, _snapshot, approved_path, _reviewed_content = _promotion_argv(
        tmp_path,
        monkeypatch,
    )
    with patch.object(
        review_cli._ReceiptStore,
        "finalize",
        side_effect=OSError("injected final receipt failure"),
    ):
        assert review_cli.main(argv) == 3
    pending = json.loads(capsys.readouterr().out)
    first_digest = str(pending["approved_sha256"])

    replacement = "A later independent reviewed replacement.\n"
    review_assets.write_reviewed_global_knowledge(
        approved_path,
        replacement,
        expected_approved_sha256=first_digest,
    )
    replacement_digest = hashlib.sha256(replacement.encode("utf-8")).hexdigest()

    assert review_cli.main(argv) == 3
    conflict = json.loads(capsys.readouterr().out)
    assert conflict["status"] == "receipt_pending_state_conflict"
    assert conflict["retry_safe"] is False
    assert review_assets.approved_knowledge_sha256(approved_path) == replacement_digest


def test_failed_temporary_write_does_not_publish_a_partial_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    argv, snapshot, _approved_path, reviewed_content = _promotion_argv(
        tmp_path,
        monkeypatch,
    )
    identity = review_cli._promotion_identity(
        snapshot_sha256=argv[argv.index("--expected-snapshot-sha256") + 1],
        candidate_path=argv[argv.index("--candidate-path") + 1],
        candidate_sha256=argv[argv.index("--expected-candidate-sha256") + 1],
        approved_path=argv[argv.index("--approved-path") + 1],
        previous_approved_sha256="absent",
        reviewed_content=reviewed_content,
    )
    receipt_id = review_cli._receipt_id(identity)

    with review_cli._ReceiptStore(snapshot / "manifest.json") as store:
        with patch.object(
            review_cli,
            "_write_all",
            side_effect=OSError("injected partial write"),
        ):
            with pytest.raises(OSError, match="partial write"):
                store.reserve(receipt_id, identity)

    receipt_dir = snapshot / "promotion-receipts"
    assert not (receipt_dir / f"{receipt_id}.pending.json").exists()
    assert not (receipt_dir / f"{receipt_id}.json").exists()
    assert list(receipt_dir.glob("*.tmp")) == []
