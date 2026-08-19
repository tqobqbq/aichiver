from __future__ import annotations

import os

import pytest

from aichiver.site_ai.source.candidates import (
    CandidateScope,
    CandidateStore,
    CandidateStoreError,
)

from aichiver.site_ai.workflow.state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    OP_CHANGE,
    OP_CREATE,
    OP_DELETE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    allowed_review_actions,
)


def test_candidate_snapshot_survives_claim_turnover_and_detects_tampering(
    tmp_path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    first_scope = CandidateScope(job_id=7, claim_epoch=1)
    work = store.create_workspace(first_scope, package_id=1)
    (work / "router.py").write_text(
        "def route(ctx, url):\n    return object()\n", encoding="utf-8"
    )
    (work / "lifecycle.py").write_text(
        "def prepare(ctx):\n    pass\n" "def trial(ctx):\n    pass\n",
        encoding="utf-8",
    )

    first = store.freeze(first_scope)
    assert first.creator_epoch == 1
    assert store.verify(first) == first
    assert "/claims/1/work" in store.workspace_path(first_scope).as_posix()
    assert f"/snapshots/{first.digest}/tree" in store.snapshot_path(first).as_posix()

    second_scope = CandidateScope(job_id=7, claim_epoch=2)
    second_work = store.checkout(first, second_scope, package_id=1)
    (second_work / "router.py").write_text(
        "def route(ctx, url):\n    return {'changed': True}\n",
        encoding="utf-8",
    )
    second = store.freeze(second_scope)
    assert second.digest != first.digest
    assert store.tree(first).get("router.py").data.endswith(b"return object()\n")
    assert store.discard_workspace(first_scope, expected_package_id=1) is True
    assert store.workspace_path(second_scope).exists()

    sealed_file = store.snapshot_path(first) / "router.py"
    os.chmod(sealed_file, 0o600)
    sealed_file.write_text("tampered\n", encoding="utf-8")
    with pytest.raises(CandidateStoreError, match="sealed candidate bytes changed"):
        store.verify(first)


def test_candidate_store_rejects_symlinks(tmp_path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (source / "escape.py").symlink_to(tmp_path / "outside.py")
    store = CandidateStore(tmp_path / "candidates")

    with pytest.raises(CandidateStoreError, match="source tree is invalid"):
        store.create_workspace(
            CandidateScope(job_id=1, claim_epoch=1),
            package_id=1,
            source=source,
        )


def test_review_actions_are_whitelisted_by_operation() -> None:
    digest = "a" * 64
    expected = frozenset({ACTION_ACCEPT, ACTION_MODIFY, ACTION_REJECT})

    for operation in (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR):
        assert (
            allowed_review_actions(
                operation,
                STATE_AWAITING_REVIEW,
                digest,
            )
            == expected
        )
    for operation in (OP_SELECT, OP_DELETE, "corrupt"):
        assert not allowed_review_actions(
            operation,
            STATE_AWAITING_REVIEW,
            digest,
        )
    assert allowed_review_actions(
        OP_REPAIR,
        STATE_ACTIVATION_FAILED,
        None,
    ) == frozenset({ACTION_MODIFY})
    assert not allowed_review_actions(
        OP_CREATE,
        STATE_ACTIVATION_FAILED,
        None,
    )
