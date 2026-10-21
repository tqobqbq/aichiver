from __future__ import annotations

import pytest

from aichiver.packages.source.contracts import PackageReleaseError
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION, CurrentReleaseReader


class _Session:
    def __init__(self, commit: str | None) -> None:
        self.commit = commit

    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def scalar(self, _statement: object) -> str | None:
        return self.commit


def test_package_zero_uses_deployment_until_its_first_publication(store) -> None:
    reader = CurrentReleaseReader(store.layout, store.exports, lambda: _Session(PACKAGE_ZERO_REVISION))

    snapshot = reader.current(0)

    assert snapshot.source == store.layout.default_package_root
    assert snapshot.revision == PACKAGE_ZERO_REVISION


def test_package_zero_loads_its_published_commit_and_honors_inactive_state(store) -> None:
    commit = store.commit(10, 1, {"router.py": b"repaired default"})
    snapshot = CurrentReleaseReader(store.layout, store.exports, lambda: _Session(commit)).current(0)
    assert snapshot.revision == commit
    assert snapshot.source.joinpath("router.py").read_bytes() == b"repaired default"
    with pytest.raises(PackageReleaseError):
        CurrentReleaseReader(store.layout, store.exports, lambda: _Session(None)).current(0)


def test_nonzero_current_revision_comes_from_the_database(store) -> None:
    commit = store.commit(10, 1, {"router.py": b"db-current"})
    reader = CurrentReleaseReader(store.layout, store.exports, lambda: _Session(commit))

    snapshot = reader.current(9)

    assert snapshot.revision == commit
    assert snapshot.source.joinpath("router.py").read_bytes() == b"db-current"
    with pytest.raises(PackageReleaseError):
        CurrentReleaseReader(store.layout, store.exports, lambda: _Session(None)).current(9)
