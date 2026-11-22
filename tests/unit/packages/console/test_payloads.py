from __future__ import annotations

import base64
from pathlib import Path
import shutil

import pytest

from aichiver.packages.console import payloads
from aichiver.packages.console.contracts import MAX_CONTENT_PAGE_BYTES
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.repository import PackageRepository

_CANDIDATE = "a" * 40
_EMOJI = "🙂".encode()


def _tree(root: Path, files: dict[str, tuple[bytes, int]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, (data, mode) in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
    return root


def _file(root: Path, relative_path: str, *, offset: int = 0, limit: int = 4) -> dict[str, object]:
    return payloads.file_payload(
        root, relative_path, identity_key="candidate_commit_oid", commit_oid=_CANDIDATE,
        offset=offset, limit=limit,
    )


def _file_pages(root: Path, relative_path: str, *, limit: int) -> tuple[bytes, list[dict[str, object]]]:
    chunks: list[bytes] = []
    pages: list[dict[str, object]] = []
    offset = 0
    while True:
        page = _file(root, relative_path, offset=offset, limit=limit)
        pages.append(page)
        content = str(page["content"])
        chunks.append(content.encode())
        offset += int(str(page["content_bytes"]))
        if offset == page["size"]:
            return b"".join(chunks), pages


def _diff_pages(base: Path | None, candidate: Path, *, limit: int) -> tuple[bytes, list[dict[str, object]]]:
    repository = PackageRepository(PackageLayout(candidate.parent / "state", candidate))
    repository.ensure()
    base_commit = None
    if base is not None:
        shutil.copytree(base, repository.layout.candidate_workspace(1), dirs_exist_ok=True)
        base_commit = repository.commit_candidate(job_id=1, claim_epoch=1, base_commit=None)
    shutil.copytree(candidate, repository.layout.candidate_workspace(2), dirs_exist_ok=True)
    candidate_commit = repository.commit_candidate(job_id=2, claim_epoch=1, base_commit=base_commit)
    chunks: list[bytes] = []
    pages: list[dict[str, object]] = []
    offset = 0
    while True:
        page = payloads.candidate_diff_payload(
            repository, candidate_commit_oid=candidate_commit,
            base_commit_oid=base_commit, offset=offset, limit=limit,
        )
        pages.append(page)
        chunks.append(str(page["content"]).encode())
        offset += int(str(page["content_bytes"]))
        if offset == page["total_bytes"]:
            return b"".join(chunks), pages


def test_text_pages_join_across_a_multibyte_boundary(tmp_path: Path) -> None:
    content = b"ab" + _EMOJI + b"cd\n"
    root = _tree(tmp_path / "candidate", {"a.txt": (content, 0o644)})

    joined, pages = _file_pages(root, "a.txt", limit=4)

    assert joined == content
    assert [page["content"] for page in pages] == ["ab", "🙂", "cd\n"]
    assert [page["offset"] for page in pages] == [0, 2, 6]
    assert [page["content_bytes"] for page in pages] == [2, 4, 3]
    assert all(page["type"] == "text" for page in pages)
    assert all(page["candidate_commit_oid"] == _CANDIDATE for page in pages)


@pytest.mark.parametrize(
    ("content", "text"),
    [
        (b"", True),
        ("π🙂 mixed\n".encode(), True),
        (b"\x00binary", False),
        ("π🙂".encode()[:-1], False),
        (b"\xff\xfe", False),
    ],
)
def test_classification_requires_nul_free_utf8(tmp_path: Path, content: bytes, text: bool) -> None:
    root = _tree(tmp_path / "candidate", {"a.bin": (content, 0o644)})

    assert (_file(root, "a.bin", limit=64)["type"] == "text") is text


def test_binary_file_returns_metadata_without_a_content_page(tmp_path: Path) -> None:
    content = b"\x00\xff\x01binary\x00tail"
    root = _tree(tmp_path / "candidate", {"b.bin": (content, 0o755)})

    assert _file(root, "b.bin", limit=4) == {
        "candidate_commit_oid": _CANDIDATE, "path": "b.bin", "size": len(content),
        "executable": True, "type": "bytes",
    }


@pytest.mark.parametrize(("content", "offset"), [(b"", 0), (b"complete\n", 9)])
def test_offset_at_the_end_returns_an_empty_final_page(
    tmp_path: Path, content: bytes, offset: int
) -> None:
    root = _tree(tmp_path / "candidate", {"a.txt": (content, 0o644)})

    page = _file(root, "a.txt", offset=offset)

    assert (page["content"], page["content_bytes"], page["offset"], page["size"]) == ("", 0, offset, offset)


@pytest.mark.parametrize(
    ("offset", "limit", "message"),
    [
        (3, 4, "^offset splits a UTF-8 code point$"),
        (7, 4, "^offset exceeds the content length$"),
    ],
)
def test_invalid_page_requests_are_rejected(
    tmp_path: Path, offset: int, limit: int, message: str
) -> None:
    root = _tree(tmp_path / "candidate", {"a.txt": (b"ab" + _EMOJI, 0o644)})

    with pytest.raises(ValueError, match=message):
        _file(root, "a.txt", offset=offset, limit=limit)


@pytest.mark.parametrize("path", ["", "../outside", "/etc/passwd", "a/./b", "a\\b", "a//b", "a/", "a\x00b"])
def test_file_paths_must_be_canonical_and_relative(tmp_path: Path, path: str) -> None:
    root = _tree(tmp_path / "candidate", {"a.txt": (b"a", 0o644)})

    with pytest.raises(ValueError, match="package file path is invalid"):
        _file(root, path)
    with pytest.raises(LookupError):
        _file(root, "missing.txt")


def test_current_directory_path_keeps_its_existing_not_a_file_result(tmp_path: Path) -> None:
    with pytest.raises(LookupError, match="package file does not exist: "):
        _file(tmp_path, ".")


def test_file_list_pages_in_utf8_byte_order(tmp_path: Path) -> None:
    root = _tree(
        tmp_path / "candidate",
        {"b.bin": (b"\x00\x01", 0o755), "a.txt": (b"one\n", 0o644), "nested/c.txt": (b"two\n", 0o644)},
    )

    pages = [
        payloads.file_list_payload(
            root, identity_key="commit_oid", commit_oid=_CANDIDATE, offset=offset, limit=2
        )
        for offset in (0, 2)
    ]

    assert [[row["path"] for row in page["items"]] for page in pages] == [  # type: ignore[union-attr]
        ["a.txt", "b.bin"], ["nested/c.txt"],
    ]
    assert [(page["total"], page["offset"]) for page in pages] == [(3, 0), (3, 2)]
    assert pages[0]["items"][1] == {"path": "b.bin", "size": 2, "executable": True}  # type: ignore[index]


def test_diff_pages_rebuild_the_whole_diff(tmp_path: Path) -> None:
    base = _tree(tmp_path / "base", {"drop.py": (b"gone\n", 0o644), "text.py": (b"one\ntwo\n", 0o644)})
    candidate = _tree(
        tmp_path / "candidate",
        {"text.py": (b"one\ntwo\nthree", 0o644), "unicode\nname.py": ("π\n".encode(), 0o644)},
    )

    joined, pages = _diff_pages(base, candidate, limit=23)
    whole, single = _diff_pages(base, candidate, limit=MAX_CONTENT_PAGE_BYTES)

    assert len(pages) > 1 and len(single) == 1
    assert joined == whole
    assert all(page["total_bytes"] == len(joined) for page in pages)
    assert pages[0]["base_commit_oid"] is not None
    assert all(
        (page["base_commit_oid"], page["candidate_commit_oid"])
        == (single[0]["base_commit_oid"], single[0]["candidate_commit_oid"])
        for page in pages
    )
    assert '+++ "b/unicode\\nname.py"\n' in whole.decode()


def test_diff_preserves_modes_additions_deletions_and_binaries(tmp_path: Path) -> None:
    base = _tree(tmp_path / "base", {
        "drop.py": (b"gone\n", 0o644), "keep.py": (b"pass\n", 0o644),
        "drop.bin": (b"\x00gone", 0o644), "change.bin": (b"\x00old", 0o644),
    })
    candidate = _tree(
        tmp_path / "candidate",
        {
            "add.bin": (b"\x00\xffnew", 0o644),
            "change.bin": (b"\x00newer", 0o644),
            "keep.py": (b"pass\n", 0o755),
            "tail.txt": (b"no newline", 0o644),
        },
    )

    content = _diff_pages(base, candidate, limit=MAX_CONTENT_PAGE_BYTES)[0].decode()

    assert "--- /dev/null (binary; size=0)\n+++ b/add.bin (binary; size=5)\n" in content
    assert "Binary file added.\n" in content
    assert "--- a/change.bin (binary; size=4)\n+++ b/change.bin (binary; size=6)\nBinary file modified.\n" in content
    assert "--- a/drop.bin (binary; size=5)\n+++ /dev/null (binary; size=0)\nBinary file deleted.\n" in content
    assert base64.b64encode(b"\x00\xffnew").decode() not in content
    assert "mode add.bin: absent -> 100644\n" in content
    assert "--- a/drop.py\n+++ /dev/null\n" in content
    assert "mode drop.py: 100644 -> absent\n" in content
    assert "mode keep.py: 100644 -> 100755\n" in content
    assert "--- a/keep.py" not in content
    assert "+no newline\n\\ No newline at end of file\n" in content


def test_diff_without_a_base_adds_every_file(tmp_path: Path) -> None:
    candidate = _tree(tmp_path / "candidate", {"a.py": (b"two\n", 0o644)})

    page = _diff_pages(None, candidate, limit=MAX_CONTENT_PAGE_BYTES)[1][0]

    assert page["base_commit_oid"] is None
    assert "--- /dev/null\n+++ b/a.py\n" in str(page["content"])


def test_diff_classifies_the_full_blob_as_utf8_and_quotes_unusual_paths(tmp_path: Path) -> None:
    path = 'nested/π\t"file".txt'
    candidate = _tree(tmp_path / "candidate", {path: (b"a" * 9000 + b"\xff", 0o755)})

    content = _diff_pages(None, candidate, limit=MAX_CONTENT_PAGE_BYTES)[0].decode()

    assert '+++ "b/nested/\\u03c0\\t\\"file\\".txt" (binary; size=9001)\n' in content
    assert "Binary file added.\n" in content
    assert "100755\n" in content


def test_diff_shows_gitlink_revisions_without_reading_external_commit_objects(tmp_path: Path) -> None:
    repository = PackageRepository(PackageLayout(tmp_path / "state", tmp_path / "default"))
    repository.ensure()
    index_env = {"GIT_INDEX_FILE": str(tmp_path / "git.index")}
    old_oid, new_oid = "1" * 40, "2" * 40

    def commit(gitlink: str | None) -> str:
        repository._git("read-tree", "--empty", env=index_env)
        if gitlink is not None:
            repository._git("update-index", "--add", "--cacheinfo", f"160000,{gitlink},vendor", env=index_env)
        tree = repository._text("write-tree", env=index_env)
        return repository._text("commit-tree", tree, "-m", "gitlink fixture")

    empty, first, second = commit(None), commit(old_oid), commit(new_oid)

    def diff(base: str | None, candidate: str) -> str:
        return str(payloads.candidate_diff_payload(
            repository, base_commit_oid=base, candidate_commit_oid=candidate,
            offset=0, limit=MAX_CONTENT_PAGE_BYTES,
        )["content"])

    added = diff(empty, first)
    changed = diff(first, second)
    removed = diff(second, empty)
    assert diff(None, first) == added
    assert f"+Subproject commit {old_oid}\n" in added
    assert "mode vendor: absent -> 160000\n" in added
    assert f"-Subproject commit {old_oid}\n+Subproject commit {new_oid}\n" in changed
    assert f"-Subproject commit {new_oid}\n" in removed
    assert "mode vendor: 160000 -> absent\n" in removed


def test_commit_pages_reuse_classification_and_read_bounded_ranges(tmp_path, monkeypatch):
    root = _tree(tmp_path / "candidate", {"large.txt": (b"a" * 200_000, 0o644)})
    first = _file(root, "large.txt", limit=64)
    assert first["content_bytes"] == 64
    original_open = Path.open
    reads = []

    class Reader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.stream.close()

        def seek(self, offset):
            return self.stream.seek(offset)

        def read(self, size):
            reads.append(size)
            return self.stream.read(size)

    monkeypatch.setattr(Path, "open", lambda path, *args, **kwargs: Reader(original_open(path, *args, **kwargs)))
    second = _file(root, "large.txt", offset=64, limit=64)
    assert second["content"] == "a" * 64
    assert reads == [65]


def test_commit_diff_is_generated_once_across_pages(tmp_path, monkeypatch):
    candidate = _tree(tmp_path / "candidate", {"a.py": (b"two\n", 0o644)})
    original_diff = payloads._source_diff
    calls = []

    def diff(repository, base, candidate):
        calls.append((base, candidate))
        return original_diff(repository, base, candidate)

    monkeypatch.setattr(payloads, "_source_diff", diff)
    joined, pages = _diff_pages(None, candidate, limit=4)
    assert len(pages) > 1
    assert b"+two\n" in joined
    assert calls == [(None, pages[0]["candidate_commit_oid"])]


def test_deployment_source_reflects_file_and_content_changes(tmp_path):
    root = _tree(tmp_path / "deployment", {"a.txt": (b"text", 0o644)})
    options = {"identity_key": "commit_oid", "commit_oid": None, "offset": 0, "limit": 4}
    assert payloads.file_payload(root, "a.txt", **options)["type"] == "text"
    assert payloads.file_list_payload(root, **options)["total"] == 1

    (root / "a.txt").write_bytes(b"\x00new")
    (root / "b.txt").write_text("added")

    page = payloads.file_payload(root, "a.txt", **options)
    assert page["type"] == "bytes"
    assert page["size"] == 4
    assert "content" not in page
    assert payloads.file_list_payload(root, **options)["total"] == 2
