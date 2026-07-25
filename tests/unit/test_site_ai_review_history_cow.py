from __future__ import annotations

import json
import multiprocessing
import os
import stat
from pathlib import Path

import pytest

from webarchiver.site_ai import review_assets
from webarchiver.site_ai.review_assets import (
    ReviewHistoryBudgetExceeded,
    ReviewHistoryError,
    append_review_event_rows,
)


def _row(index: int) -> str:
    return json.dumps({"event": "reviewed", "index": index}, separators=(",", ":")) + "\n"


def _history(package: Path) -> Path:
    return package / "reviews" / "review_history.jsonl"


def _temp_paths(package: Path) -> list[Path]:
    reviews = package / "reviews"
    return sorted(reviews.glob(".review_history.*.tmp")) if reviews.is_dir() else []


def _append_in_process(
    package: str,
    index: int,
    barrier: multiprocessing.synchronize.Barrier,
    results: multiprocessing.queues.Queue,
) -> None:
    try:
        barrier.wait()
        append_review_event_rows(package, [_row(index)])
    except BaseException as exc:  # pragma: no cover - reported to the parent
        results.put(repr(exc))
    else:
        results.put(None)


def test_concurrent_processes_preserve_every_complete_row(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    context = multiprocessing.get_context("fork")
    count = 12
    barrier = context.Barrier(count)
    results = context.Queue()
    processes = [
        context.Process(
            target=_append_in_process,
            args=(str(package), index, barrier, results),
        )
        for index in range(count)
    ]

    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=20)

    assert all(not process.is_alive() for process in processes)
    assert [process.exitcode for process in processes] == [0] * count
    assert [results.get(timeout=2) for _ in processes] == [None] * count
    rows = [json.loads(line) for line in _history(package).read_text(encoding="utf-8").splitlines()]
    assert sorted(row["index"] for row in rows) == list(range(count))
    assert len(rows) == count
    assert _temp_paths(package) == []
    assert not os.path.lexists(package / "reviews" / ".review_history.lock")


def test_replace_failure_preserves_old_complete_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    append_review_event_rows(str(package), [_row(1)])
    before = _history(package).read_bytes()

    def fail_replace(*_args: object, **_kwargs: object) -> None:
        raise OSError("injected replace failure")

    monkeypatch.setattr(review_assets.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        append_review_event_rows(str(package), [_row(2)])

    assert _history(package).read_bytes() == before
    assert _temp_paths(package) == []


def test_temporary_fsync_failure_preserves_old_complete_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    append_review_event_rows(str(package), [_row(1)])
    before = _history(package).read_bytes()
    real_fsync = os.fsync

    def fail_regular(descriptor: int) -> None:
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("injected temporary fsync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(review_assets.os, "fsync", fail_regular)
    with pytest.raises(OSError, match="injected temporary fsync failure"):
        append_review_event_rows(str(package), [_row(2)])

    assert _history(package).read_bytes() == before
    assert _temp_paths(package) == []


def test_partial_temporary_write_failure_preserves_old_complete_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    append_review_event_rows(str(package), [_row(1)])
    before = _history(package).read_bytes()
    real_write = os.write
    calls = 0

    def partial_then_fail(descriptor: int, payload: bytes) -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            return real_write(descriptor, payload[: max(1, len(payload) // 2)])
        raise OSError("injected temporary write failure")

    monkeypatch.setattr(review_assets.os, "write", partial_then_fail)
    with pytest.raises(OSError, match="injected temporary write failure"):
        append_review_event_rows(str(package), [_row(2)])

    assert _history(package).read_bytes() == before
    assert _temp_paths(package) == []


def test_directory_fsync_failure_leaves_new_complete_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    append_review_event_rows(str(package), [_row(1)])
    real_fsync = os.fsync

    def fail_directory(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("injected directory fsync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(review_assets.os, "fsync", fail_directory)
    with pytest.raises(OSError, match="injected directory fsync failure"):
        append_review_event_rows(str(package), [_row(2)])

    rows = [json.loads(line) for line in _history(package).read_text(encoding="utf-8").splitlines()]
    assert [row["index"] for row in rows] == [1, 2]
    assert _temp_paths(package) == []


def test_rejects_symlink_package_root_without_touching_target(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    package = tmp_path / "package"
    package.symlink_to(target, target_is_directory=True)

    with pytest.raises(ReviewHistoryError, match="plain directory"):
        append_review_event_rows(str(package), [_row(1)])

    assert list(target.iterdir()) == []


def test_rejects_symlink_reviews_directory_without_touching_target(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    target = tmp_path / "outside-reviews"
    target.mkdir()
    (package / "reviews").symlink_to(target, target_is_directory=True)

    with pytest.raises(ReviewHistoryError, match="plain directory"):
        append_review_event_rows(str(package), [_row(1)])

    assert list(target.iterdir()) == []


def test_rejects_symlink_history_without_touching_target(tmp_path: Path) -> None:
    package = tmp_path / "package"
    reviews = package / "reviews"
    reviews.mkdir(parents=True)
    target = tmp_path / "outside"
    target.write_bytes(b"outside\n")
    _history(package).symlink_to(target)

    with pytest.raises(ReviewHistoryError, match="plain regular file"):
        append_review_event_rows(str(package), [_row(1)])

    assert target.read_bytes() == b"outside\n"


def test_never_follows_a_colliding_temporary_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    reviews = package / "reviews"
    reviews.mkdir(parents=True)
    _history(package).write_text(_row(0), encoding="utf-8")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside\n")
    (reviews / ".review_history.forced.tmp").symlink_to(outside)
    monkeypatch.setattr(review_assets.secrets, "token_hex", lambda _size: "forced")

    with pytest.raises(ReviewHistoryError, match="unique.*temporary"):
        append_review_event_rows(str(package), [_row(1)])

    assert _history(package).read_text(encoding="utf-8") == _row(0)
    assert outside.read_bytes() == b"outside\n"


def test_total_history_budget_rejects_append_without_changing_old_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    append_review_event_rows(str(package), [_row(1)])
    before = _history(package).read_bytes()
    monkeypatch.setattr(
        review_assets,
        "REVIEW_HISTORY_MAX_BYTES",
        len(before) + len(_row(2).encode("utf-8")) - 1,
    )

    with pytest.raises(ReviewHistoryBudgetExceeded, match="review history exceeds"):
        append_review_event_rows(str(package), [_row(2)])

    assert _history(package).read_bytes() == before
    assert _temp_paths(package) == []


def test_batch_budget_is_checked_before_touching_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "missing"
    monkeypatch.setattr(review_assets, "REVIEW_HISTORY_MAX_BYTES", 8)

    with pytest.raises(ReviewHistoryBudgetExceeded, match="batch exceeds"):
        append_review_event_rows(str(package), [_row(1)])

    assert not package.exists()


def test_existing_history_over_budget_is_rejected_without_rewrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "package"
    reviews = package / "reviews"
    reviews.mkdir(parents=True)
    existing = (_row(0) + _row(1)).encode("utf-8")
    _history(package).write_bytes(existing)
    monkeypatch.setattr(review_assets, "REVIEW_HISTORY_MAX_BYTES", len(existing) - 1)

    with pytest.raises(ReviewHistoryBudgetExceeded, match="existing review history"):
        append_review_event_rows(str(package), [_row(2)])

    assert _history(package).read_bytes() == existing
    assert _temp_paths(package) == []


@pytest.mark.parametrize(
    "invalid",
    [
        b'{"event":"old"}',
        b"{broken}\n",
        b"{}\n\n",
        b"[]\n",
        b'{"value":NaN}\n',
        b"\xff\n",
    ],
)
def test_rejects_existing_incomplete_or_invalid_jsonl(
    tmp_path: Path,
    invalid: bytes,
) -> None:
    package = tmp_path / "package"
    reviews = package / "reviews"
    reviews.mkdir(parents=True)
    _history(package).write_bytes(invalid)

    with pytest.raises(ReviewHistoryError):
        append_review_event_rows(str(package), [_row(1)])

    assert _history(package).read_bytes() == invalid
    assert _temp_paths(package) == []


@pytest.mark.parametrize("invalid", ["{}", "\n", "[]\n", "{broken}\n"])
def test_rejects_incomplete_or_invalid_new_rows_before_touching_package(
    tmp_path: Path,
    invalid: str,
) -> None:
    package = tmp_path / "missing"

    with pytest.raises(ReviewHistoryError):
        append_review_event_rows(str(package), [invalid])

    assert not package.exists()
