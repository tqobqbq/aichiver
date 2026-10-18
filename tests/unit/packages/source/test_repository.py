from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.packages.source.repository import PackageRepositoryError


def test_candidate_commit_reuses_an_unchanged_tree(store) -> None:
    first = store.commit(7, 1, {"router.py": b"def select(url, name, kwargs): pass\n"})

    assert store.repository.commit_candidate(job_id=7, claim_epoch=1, base_commit=None) == first
    assert store.repository.candidate_commit(7, 1) == first
    assert store.layout.candidate_index(7, 1).is_file()


def test_global_notes_never_become_package_source(store, tmp_path: Path) -> None:
    commit = store.commit(9, 1, {"router.py": b"router\n", "GLOBAL_NOTES.md": b"# round notes\n"})

    exported = store.repository.export_commit(commit, tmp_path / "export")

    assert exported.joinpath("router.py").read_bytes() == b"router\n"
    assert not exported.joinpath("GLOBAL_NOTES.md").exists()
    assert store.layout.candidate_workspace(9, 1).joinpath("GLOBAL_NOTES.md").is_file()


def test_claims_stack_on_their_base_and_revisions_stay_listed(store, tmp_path: Path) -> None:
    first = store.commit(8, 1, {"router.py": b"first"})
    second = store.commit(8, 2, {"router.py": b"second"}, base=first)
    store.repository.retain_revision(6, second)

    assert store.repository.candidate_commit(8, 2) == second
    assert store.repository.revision_refs(6) == [(f"refs/packages/6/revisions/{second}", second)]
    assert {ref for ref, _commit in store.repository.job_claim_refs(8)} == {
        "refs/jobs/8/1/current", "refs/jobs/8/2/current",
    }
    exported = store.repository.export_commit(second, tmp_path / "export")
    assert exported.joinpath("router.py").read_bytes() == b"second"
    assert exported.stat().st_mode & 0o222 == 0

    store.repository.delete_refs(ref for ref, _commit in store.repository.job_claim_refs(8))
    assert store.repository.job_claim_refs(8) == []
    assert store.repository.candidate_commit(8, 1) is None


def test_diff_reads_only_changed_blobs_between_exact_commits(store, monkeypatch) -> None:
    first = store.commit(8, 1, {"router.py": b"first", "unchanged.bin": b"\0unchanged"})
    second = store.commit(8, 2, {"router.py": b"second", "unchanged.bin": b"\0unchanged"}, base=first)
    old_blob = store.repository._text("rev-parse", f"{first}:router.py")
    new_blob = store.repository._text("rev-parse", f"{second}:router.py")
    original_git = store.repository._git
    reads = []

    def git(*arguments, **options):
        if arguments[0] == "cat-file":
            reads.append(options["input"])
        return original_git(*arguments, **options)

    monkeypatch.setattr(store.repository, "_git", git)
    changes = list(store.repository.changed_files(first, second))

    assert [(change.path, change.old, change.new) for change in changes] == [("router.py", b"first", b"second")]
    assert reads == [f"{old_blob}\n{new_blob}\n".encode()]
    assert list(store.repository.changed_files(second, second)) == []
    assert len(reads) == 1


def test_diff_against_empty_tree_includes_unchanged_files_from_parent_commits(store) -> None:
    first = store.commit(8, 1, {"router.py": b"first", "keep.py": b"keep"})
    second = store.commit(8, 2, {"router.py": b"second", "keep.py": b"keep"}, base=first)

    changes = list(store.repository.changed_files(None, second))

    assert [(change.path, change.old_mode, change.old, change.new) for change in changes] == [
        ("keep.py", "absent", b"", b"keep"),
        ("router.py", "absent", b"", b"second"),
    ]


def test_failed_git_archive_never_publishes_an_export(store, tmp_path: Path) -> None:
    destination = tmp_path / "export"

    with pytest.raises(PackageRepositoryError):
        store.repository.export_commit("missing-commit", destination)

    assert not destination.exists()
    assert not list(tmp_path.glob(".export.*"))
