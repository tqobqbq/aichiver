from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.package.tree import REGULAR_FILE_MODE
from aichiver.site_ai.source.accepted import AcceptedSourceReader
from aichiver.site_ai.source.current import CurrentReleaseReader
from tests.unit.site_ai.source.support import _prepare, _store, _tree


def test_read_only_current_reader_matches_the_governance_store(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _store(tmp_path)
    tree = _tree(
        (
            "router.py",
            b"def route(ctx, url): return object()\n",
            REGULAR_FILE_MODE,
        )
    )
    prepared = _prepare(repository, 7, "publish", tree)
    release = releases.materialize_prepared(prepared)
    repository.advance_accepted(prepared)
    expected = releases.activate(release, expected_current=None)

    accepted = AcceptedSourceReader(layout)
    current = CurrentReleaseReader(layout, accepted)
    observed = accepted.accepted(7)

    assert observed is not None
    assert observed.commit_oid == prepared.commit_oid
    assert observed.tree_oid == prepared.tree_oid
    assert current.current(7) == expected
    assert {name for name in dir(accepted) if not name.startswith("_")} == {
        "accepted"
    }
    assert {name for name in dir(current) if not name.startswith("_")} == {
        "current"
    }


def test_read_only_current_reader_resolves_bootstrapped_package_zero(
    tmp_path: Path,
) -> None:
    layout, _repository, releases = _store(tmp_path)
    layout.default_package_root.joinpath("router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    expected = releases.deploy_default()

    current = CurrentReleaseReader(layout, AcceptedSourceReader(layout))

    assert current.current(0) == expected
