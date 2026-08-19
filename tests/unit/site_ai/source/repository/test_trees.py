from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import sys

import pytest

import aichiver.site_ai.package.tree as package_tree_module
import aichiver.site_ai.source.repository.trees as repository_trees_module
from aichiver.site_ai.package.tree import (
    EXECUTABLE_FILE_MODE,
    PackageTree,
    PackageTreeCaptureLimits,
    PackageTreeChanged,
    PackageTreeError,
    PackageTreeLimitExceeded,
    REGULAR_FILE_MODE,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)
from aichiver.site_ai.source.repository import (
    PackageRepository,
    PackageRepositoryError,
    PackageRepositoryTimeout,
)
from tests.unit.site_ai.source.support import _prepare, _store, _tree


def test_tree_captures_nested_unicode_bytes_and_executable_mode(
    tmp_path: Path,
) -> None:
    root = tmp_path / "candidate"
    nested = root / "模块 with space" / "deep"
    nested.mkdir(parents=True)
    script = nested / "抓取.py"
    script.write_bytes(b"#!/usr/bin/env python3\r\nprint('ok')\r\n")
    script.chmod(0o750)
    (root / "router.py").write_bytes(b"def route(ctx, url):\n    return object()\n")

    captured = PackageTree.capture(root)

    entry = captured.get("模块 with space/deep/抓取.py")
    assert entry is not None
    assert entry.data.endswith(b"\r\n")
    assert entry.mode == EXECUTABLE_FILE_MODE
    assert len(captured.digest) == 64


@pytest.mark.parametrize(
    "field_name",
    [
        "max_files",
        "max_entries",
        "max_file_bytes",
        "max_total_bytes",
        "max_depth",
        "max_total_path_bytes",
    ],
)
@pytest.mark.parametrize("invalid", [-1, True, 1.5])
def test_tree_capture_limits_require_non_negative_integers(
    field_name: str,
    invalid: object,
) -> None:
    with pytest.raises(ValueError, match=rf"^{field_name} must be"):
        PackageTreeCaptureLimits(**{field_name: invalid})  # type: ignore[arg-type]


def test_tree_capture_file_size_boundary_is_exact(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    payload = root / "PRIVATE_FILE_LIMIT_SENTINEL.bin"
    payload.write_bytes(b"1234")
    limits = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_file_bytes=4)

    assert PackageTree.capture(root, limits=limits).get(payload.name) is not None
    payload.write_bytes(b"12345")

    with pytest.raises(PackageTreeLimitExceeded) as captured:
        PackageTree.capture(root, limits=limits)
    assert str(captured.value) == "package tree exceeds capture limits"
    assert payload.name not in str(captured.value)
    assert os.fspath(root) not in str(captured.value)


def test_tree_capture_total_size_boundary_is_exact(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "a.bin").write_bytes(b"12")
    second = root / "b.bin"
    second.write_bytes(b"345")
    limits = replace(
        SITE_AI_CANDIDATE_TREE_LIMITS,
        max_file_bytes=4,
        max_total_bytes=5,
    )

    assert len(PackageTree.capture(root, limits=limits).entries) == 2
    second.write_bytes(b"3456")

    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=limits)


def test_tree_capture_file_and_entry_count_boundaries_are_exact(
    tmp_path: Path,
) -> None:
    root = tmp_path / "candidate"
    nested = root / "nested"
    nested.mkdir(parents=True)
    (nested / "a.py").write_bytes(b"")
    file_limits = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_files=1)
    entry_limits = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_entries=2)

    assert len(PackageTree.capture(root, limits=file_limits).entries) == 1
    assert len(PackageTree.capture(root, limits=entry_limits).entries) == 1
    (root / "b.py").write_bytes(b"")

    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=file_limits)
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=entry_limits)


def test_tree_capture_depth_boundary_is_exact(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    nested = root / "one" / "two"
    nested.mkdir(parents=True)
    (nested / "payload.py").write_bytes(b"")

    accepted = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_depth=3)
    rejected = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_depth=2)
    assert len(PackageTree.capture(root, limits=accepted).entries) == 1
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=rejected)


def test_tree_capture_cumulative_path_bytes_boundary_is_exact(
    tmp_path: Path,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    (root / "a").write_bytes(b"")
    (root / "é").write_bytes(b"")

    accepted = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_total_path_bytes=3)
    rejected = replace(SITE_AI_CANDIDATE_TREE_LIMITS, max_total_path_bytes=2)
    assert len(PackageTree.capture(root, limits=accepted).entries) == 2
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=rejected)


def test_tree_capture_reads_one_byte_past_stat_budget_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    payload = root / "payload.bin"
    payload.write_bytes(b"1234")
    limits = replace(
        SITE_AI_CANDIDATE_TREE_LIMITS,
        max_file_bytes=4,
        max_total_bytes=4,
    )
    real_open = package_tree_module.os.open
    real_read = package_tree_module.os.read
    payload_descriptor: int | None = None
    grew = False

    def track_open(
        path: str | Path,
        flags: int,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal payload_descriptor
        descriptor = real_open(path, flags, dir_fd=dir_fd)
        if path == payload.name and dir_fd is not None:
            payload_descriptor = descriptor
        return descriptor

    def grow_before_read(descriptor: int, size: int) -> bytes:
        nonlocal grew
        if descriptor == payload_descriptor and not grew:
            grew = True
            with payload.open("ab") as stream:
                stream.write(b"5")
        return real_read(descriptor, size)

    monkeypatch.setattr(package_tree_module.os, "open", track_open)
    monkeypatch.setattr(package_tree_module.os, "read", grow_before_read)
    with pytest.raises(PackageTreeLimitExceeded):
        PackageTree.capture(root, limits=limits)
    assert grew


def test_tree_capture_rejects_file_to_symlink_open_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    payload = root / "payload.bin"
    moved = root / "moved.bin"
    payload.write_bytes(b"payload")
    real_open = package_tree_module.os.open
    swapped = False

    def swap_before_open(
        path: str | Path,
        flags: int,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal swapped
        if path == payload.name and dir_fd is not None and not swapped:
            swapped = True
            payload.rename(moved)
            payload.symlink_to(moved)
        return real_open(path, flags, dir_fd=dir_fd)

    monkeypatch.setattr(package_tree_module.os, "open", swap_before_open)
    with pytest.raises(PackageTreeChanged):
        PackageTree.capture(root)
    assert swapped


def test_tree_capture_bounded_and_unbounded_digests_match(tmp_path: Path) -> None:
    root = tmp_path / "candidate"
    nested = root / "unicode-模块"
    nested.mkdir(parents=True)
    (root / "router.py").write_bytes(b"router")
    (nested / "payload.bin").write_bytes(b"payload")

    assert (
        PackageTree.capture(root).digest
        == PackageTree.capture(
            root,
            limits=None,
        ).digest
    )


@pytest.mark.parametrize(
    "changed",
    [
        _tree(("renamed.py", b"one", REGULAR_FILE_MODE)),
        _tree(("a.py", b"two", REGULAR_FILE_MODE)),
        _tree(("a.py", b"one", EXECUTABLE_FILE_MODE)),
        _tree(
            ("a.py", b"one", REGULAR_FILE_MODE),
            ("nested/new file.txt", b"", REGULAR_FILE_MODE),
        ),
    ],
)
def test_tree_digest_covers_path_content_mode_and_membership(
    changed: PackageTree,
) -> None:
    original = _tree(("a.py", b"one", REGULAR_FILE_MODE))
    assert changed.digest != original.digest


@pytest.mark.parametrize(
    ("relative", "kind"),
    [
        (".git/config", "file"),
        ("nested/__pycache__/module.pyc", "file"),
        ("nested/.tox/result.txt", "file"),
        ("nested/empty", "directory"),
        ("linked.py", "symlink"),
        ("pipe", "fifo"),
    ],
)
def test_tree_rejects_non_publishable_entries(
    tmp_path: Path,
    relative: str,
    kind: str,
) -> None:
    root = tmp_path / "candidate"
    root.mkdir()
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if kind == "file":
        target.write_bytes(b"generated")
    elif kind == "directory":
        target.mkdir()
    elif kind == "symlink":
        target.symlink_to(root / "missing")
    else:
        os.mkfifo(target)

    with pytest.raises(PackageTreeError):
        PackageTree.capture(root)


def test_tree_rejects_top_level_python_cache_with_exact_error(
    tmp_path: Path,
) -> None:
    root = tmp_path / "package-zero"
    cache = root / "__pycache__"
    cache.mkdir(parents=True)
    marker = cache / "router.cpython-313.pyc"
    marker.write_bytes(b"generated")

    with pytest.raises(
        PackageTreeError,
        match=r"^generated cache directory is not accepted: __pycache__$",
    ):
        PackageTree.capture(root)

    assert marker.read_bytes() == b"generated"


def test_tree_rejects_cache_paths_and_file_prefix_collisions_from_entries() -> None:
    with pytest.raises(PackageTreeError):
        _tree(("nested/__pycache__/x.py", b"", REGULAR_FILE_MODE))

    with pytest.raises(PackageTreeError, match="file/directory collision"):
        _tree(
            ("module", b"file", REGULAR_FILE_MODE),
            ("module/child.py", b"child", REGULAR_FILE_MODE),
        )


def test_tree_for_commit_is_strictly_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(("router.py", b"read only", REGULAR_FILE_MODE))
    prepared = _prepare(repository, 28, "read-only", tree)

    def reject_write(_tree: PackageTree) -> str:
        raise AssertionError("tree_for_commit attempted an object write")

    monkeypatch.setattr(repository, "_write_tree_locked", reject_write)
    assert repository.tree_for_commit(prepared.commit_oid) == tree


def test_tree_for_commit_accepts_exact_git_tree_capture_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(
        ("b", b"345", REGULAR_FILE_MODE),
        ("nested/a", b"12", EXECUTABLE_FILE_MODE),
    )
    prepared = _prepare(repository, 30, "bounded-read", tree)
    exact = PackageTreeCaptureLimits(
        max_files=2,
        max_entries=3,
        max_file_bytes=3,
        max_total_bytes=5,
        max_depth=2,
        max_total_path_bytes=15,
    )
    monkeypatch.setattr(
        repository_trees_module,
        "SITE_AI_CANDIDATE_TREE_LIMITS",
        exact,
    )

    assert repository.tree_for_commit(prepared.commit_oid) == tree


@pytest.mark.parametrize(
    ("field_name", "rejected_value"),
    [
        ("max_files", 1),
        ("max_entries", 2),
        ("max_file_bytes", 2),
        ("max_total_bytes", 4),
        ("max_depth", 1),
        ("max_total_path_bytes", 14),
    ],
)
def test_tree_for_commit_preflights_every_git_tree_capture_limit_before_blobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
    rejected_value: int,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    tree = _tree(
        ("b", b"345", REGULAR_FILE_MODE),
        ("nested/a", b"12", EXECUTABLE_FILE_MODE),
    )
    prepared = _prepare(repository, 31, f"reject-{field_name}", tree)
    exact = PackageTreeCaptureLimits(
        max_files=2,
        max_entries=3,
        max_file_bytes=3,
        max_total_bytes=5,
        max_depth=2,
        max_total_path_bytes=15,
    )
    monkeypatch.setattr(
        repository_trees_module,
        "SITE_AI_CANDIDATE_TREE_LIMITS",
        replace(exact, **{field_name: rejected_value}),
    )
    bounded_git = repository._git_bounded_stdout
    commands: list[str] = []

    def observe_bounded_git(*arguments: str, **kwargs):
        commands.append(arguments[0])
        return bounded_git(*arguments, **kwargs)

    monkeypatch.setattr(repository, "_git_bounded_stdout", observe_bounded_git)

    with pytest.raises(PackageTreeLimitExceeded) as captured:
        repository.tree_for_commit(prepared.commit_oid)
    assert str(captured.value) == "package tree exceeds capture limits"
    assert field_name not in str(captured.value)
    assert commands == ["ls-tree"]


def test_bounded_git_reader_stops_one_byte_past_tree_listing_budget(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    sentinel = "PRIVATE_GIT_TREE_OUTPUT_SENTINEL"

    with pytest.raises(PackageTreeLimitExceeded) as captured:
        repository._run_bounded_stdout(
            sys.executable,
            "-c",
            f"import os; os.write(1, {sentinel!r}.encode())",
            max_stdout_bytes=4,
            tree_limit_on_stdout=True,
        )

    assert str(captured.value) == "package tree exceeds capture limits"
    assert sentinel not in str(captured.value)


def test_bounded_git_blob_reader_rejects_declared_size_mismatch(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)

    with pytest.raises(
        PackageRepositoryError,
        match=r"^Git package blob size is inconsistent$",
    ):
        repository._run_bounded_stdout(
            sys.executable,
            "-c",
            "import os; os.write(1, b'12345')",
            max_stdout_bytes=4,
            tree_limit_on_stdout=False,
        )


def test_bounded_git_reader_enforces_repository_deadline(tmp_path: Path) -> None:
    layout, _repository, _releases = _store(tmp_path)
    repository = PackageRepository(layout, git_timeout_seconds=0.05)

    with pytest.raises(PackageRepositoryTimeout, match="Git deadline"):
        repository._run_bounded_stdout(
            sys.executable,
            "-c",
            "import time; time.sleep(10)",
            max_stdout_bytes=4,
            tree_limit_on_stdout=True,
        )


def test_git_blobs_preserve_raw_bytes_without_attribute_filters(
    tmp_path: Path,
) -> None:
    _layout, repository, _releases = _store(tmp_path)
    raw = b"first\r\nsecond\r\n"
    tree = _tree(
        (".gitattributes", b"*.txt text eol=lf\n", REGULAR_FILE_MODE),
        ("payload.txt", raw, REGULAR_FILE_MODE),
    )
    prepared = _prepare(repository, 11, "raw-bytes", tree)

    restored = repository.tree_for_commit(prepared.commit_oid)
    assert restored.get("payload.txt") is not None
    assert restored.get("payload.txt").data == raw  # type: ignore[union-attr]
    assert restored.digest == tree.digest
