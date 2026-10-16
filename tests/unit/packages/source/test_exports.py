from __future__ import annotations

import pytest


def test_materialize_reuses_one_read_only_export_per_commit(store, monkeypatch: pytest.MonkeyPatch) -> None:
    commit = store.commit(1, 1, {"router.py": b"exact revision\n"})

    first = store.exports.materialize(package_id=7, commit_oid=commit)

    assert first.source == store.layout.release(7, commit)
    assert first.revision == commit
    assert first.source.joinpath("router.py").read_bytes() == b"exact revision\n"
    assert first.source.joinpath("router.py").stat().st_mode & 0o222 == 0
    monkeypatch.setattr(store.repository, "export_commit", lambda *_args: pytest.fail("export rebuilt"))
    assert store.exports.materialize(package_id=7, commit_oid=commit) == first
    assert store.exports.entries() == [(7, first.source)]


def test_discarded_export_is_rebuilt_from_git(store) -> None:
    commit = store.commit(1, 1, {"router.py": b"exact revision\n"})
    first = store.exports.materialize(package_id=7, commit_oid=commit)

    assert store.exports.discard_package(7) is True
    assert not first.source.exists()
    rebuilt = store.exports.materialize(package_id=7, commit_oid=commit)
    assert rebuilt.source.joinpath("router.py").read_bytes() == b"exact revision\n"


def test_release_path_accepts_only_commit_ids(store) -> None:
    with pytest.raises(ValueError, match="commit id"):
        store.layout.release(7, "../../etc")
