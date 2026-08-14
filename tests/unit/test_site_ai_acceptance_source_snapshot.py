from __future__ import annotations

import os
from pathlib import Path
import stat
from threading import Thread

import pytest

from webarchiver.site_ai.acceptance_source_set import (
    capture_acceptance_source_set,
)
from webarchiver.site_ai.acceptance_source_snapshot import (
    ACCEPTANCE_SOURCE_SNAPSHOT_PROFILE,
    AcceptanceSourceSnapshot,
    AcceptanceSourceSnapshotError,
    cleanup_acceptance_source_snapshot,
    create_acceptance_source_snapshot,
    require_acceptance_source_snapshot,
)


def test_snapshot_materializes_complete_private_read_only_source_tree() -> None:
    live = capture_acceptance_source_set()
    snapshot = create_acceptance_source_snapshot()
    root = snapshot.root
    try:
        assert repr(snapshot) == "<AcceptanceSourceSnapshot>"
        assert snapshot.profile == ACCEPTANCE_SOURCE_SNAPSHOT_PROFILE
        assert snapshot.source_set == live
        assert snapshot.tree_sha256 == live.sha256
        assert snapshot.source_set.file_count > 300
        assert stat.S_IMODE(root.lstat().st_mode) == 0o500
        assert root.parent == Path("/tmp")
        assert (root / "alembic.ini").is_file()
        assert (
            root / "src/webarchiver/site_ai/production_disposable_guardian.py"
        ).is_file()
        assert (root / "src/webarchiver/site_ai/agent_codex.py").is_file()
        assert (root / "migrations/versions/0001_fresh_schema.py").is_file()
        assert (
            stat.S_IMODE(
                (root / "src/webarchiver/site_ai/production_disposable_guardian.py")
                .lstat()
                .st_mode
            )
            == 0o400
        )
        assert (
            require_acceptance_source_snapshot(
                snapshot,
                expected_sha256=live.sha256,
            )
            == live
        )
    finally:
        cleanup_acceptance_source_snapshot(snapshot)
    assert not root.exists()


def test_snapshot_rejects_direct_construction() -> None:
    with pytest.raises((TypeError, ValueError)):
        AcceptanceSourceSnapshot()  # type: ignore[call-arg]


def test_snapshot_detects_source_byte_mutation() -> None:
    snapshot = create_acceptance_source_snapshot()
    target = snapshot.root / "src/webarchiver/site_ai/runtime_dependencies.py"
    original = target.read_bytes()
    try:
        target.chmod(0o600)
        target.write_bytes(original + b"\n# mutation\n")
        target.chmod(0o400)
        with pytest.raises(AcceptanceSourceSnapshotError, match="changed"):
            require_acceptance_source_snapshot(
                snapshot,
                expected_sha256=snapshot.tree_sha256,
            )
    finally:
        target.chmod(0o600)
        target.write_bytes(original)
        target.chmod(0o400)
        cleanup_acceptance_source_snapshot(snapshot)


def test_snapshot_detects_unexpected_symlink_without_following_it(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.write_text("preserve", encoding="utf-8")
    snapshot = create_acceptance_source_snapshot()
    directory = snapshot.root / "src/webarchiver/site_ai"
    injected = directory / "injected.py"
    try:
        directory.chmod(0o700)
        injected.symlink_to(outside)
        directory.chmod(0o500)
        with pytest.raises(AcceptanceSourceSnapshotError, match="unsafe"):
            require_acceptance_source_snapshot(
                snapshot,
                expected_sha256=snapshot.tree_sha256,
            )
    finally:
        directory.chmod(0o700)
        injected.unlink()
        directory.chmod(0o500)
        cleanup_acceptance_source_snapshot(snapshot)
    assert outside.read_text(encoding="utf-8") == "preserve"


def test_snapshot_binds_root_mode_and_identity() -> None:
    snapshot = create_acceptance_source_snapshot()
    try:
        snapshot.root.chmod(0o700)
        with pytest.raises(AcceptanceSourceSnapshotError, match="root"):
            require_acceptance_source_snapshot(
                snapshot,
                expected_sha256=snapshot.tree_sha256,
            )
    finally:
        snapshot.root.chmod(0o500)
        cleanup_acceptance_source_snapshot(snapshot)


def test_snapshot_cleanup_capability_can_be_consumed_on_another_thread() -> None:
    snapshot = create_acceptance_source_snapshot()
    root = snapshot.root
    failures: list[BaseException] = []

    def cleanup() -> None:
        try:
            cleanup_acceptance_source_snapshot(snapshot)
        except BaseException as exc:
            failures.append(exc)

    thread = Thread(target=cleanup)
    thread.start()
    thread.join(timeout=10)

    assert not thread.is_alive()
    assert failures == []
    assert not root.exists()
    with pytest.raises(AcceptanceSourceSnapshotError, match="unavailable"):
        cleanup_acceptance_source_snapshot(snapshot)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires fork")
def test_snapshot_authority_is_not_inherited_across_fork() -> None:
    snapshot = create_acceptance_source_snapshot()
    child = os.fork()
    if child == 0:
        try:
            require_acceptance_source_snapshot(
                snapshot,
                expected_sha256=snapshot.tree_sha256,
            )
        except AcceptanceSourceSnapshotError:
            os._exit(0)
        os._exit(1)
    try:
        _pid, status = os.waitpid(child, 0)
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        cleanup_acceptance_source_snapshot(snapshot)
