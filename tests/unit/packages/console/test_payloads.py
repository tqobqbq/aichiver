from __future__ import annotations

import base64
from pathlib import Path

import pytest

from aichiver.packages.console import payloads

_CANDIDATE = "a" * 40
_BASE = "c" * 40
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
        chunks.append(content.encode() if page["encoding"] == "utf-8" else base64.b64decode(content))
        if not page["has_more"]:
            return b"".join(chunks), pages
        offset = int(str(page["next_offset"]))


def _diff_pages(base: Path | None, candidate: Path, *, limit: int) -> tuple[bytes, list[dict[str, object]]]:
    chunks: list[bytes] = []
    pages: list[dict[str, object]] = []
    offset = 0
    while True:
        page = payloads.candidate_diff_payload(
            base, candidate, candidate_commit_oid=_CANDIDATE,
            base_commit_oid=None if base is None else _BASE, offset=offset, limit=limit,
        )
        pages.append(page)
        chunks.append(str(page["content"]).encode())
        if not page["has_more"]:
            return b"".join(chunks), pages
        offset = int(str(page["next_offset"]))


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


def test_binary_file_pages_join_losslessly(tmp_path: Path) -> None:
    content = b"\x00\xff\x01binary\x00tail"
    root = _tree(tmp_path / "candidate", {"b.bin": (content, 0o755)})

    joined, pages = _file_pages(root, "b.bin", limit=4)

    assert joined == content
    assert all((page["encoding"], page["type"]) == ("base64", "bytes") for page in pages)
    assert (pages[0]["executable"], pages[0]["size"]) == (True, len(content))


@pytest.mark.parametrize(("content", "offset"), [(b"", 0), (b"complete\n", 9)])
def test_offset_at_the_end_returns_an_empty_final_page(
    tmp_path: Path, content: bytes, offset: int
) -> None:
    root = _tree(tmp_path / "candidate", {"a.txt": (content, 0o644)})

    page = _file(root, "a.txt", offset=offset)

    assert (page["content"], page["content_bytes"], page["has_more"], page["next_offset"]) == (
        "", 0, False, None
    )


@pytest.mark.parametrize(
    ("offset", "limit", "message"),
    [
        (3, 4, "^offset splits a UTF-8 code point$"),
        (7, 4, "^offset exceeds the content length$"),
        (0, 3, "^limit must be between 4 and 262144$"),
    ],
)
def test_invalid_page_requests_are_rejected(
    tmp_path: Path, offset: int, limit: int, message: str
) -> None:
    root = _tree(tmp_path / "candidate", {"a.txt": (b"ab" + _EMOJI, 0o644)})

    with pytest.raises(ValueError, match=message):
        _file(root, "a.txt", offset=offset, limit=limit)


@pytest.mark.parametrize("path", ["../outside", "/etc/passwd", "a/./b", "a\\b"])
def test_file_paths_must_be_canonical_and_relative(tmp_path: Path, path: str) -> None:
    root = _tree(tmp_path / "candidate", {"a.txt": (b"a", 0o644)})

    with pytest.raises(ValueError, match="package file path is invalid"):
        _file(root, path)
    with pytest.raises(LookupError):
        _file(root, "missing.txt")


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
    assert [(page["total"], page["has_more"], page["next_offset"]) for page in pages] == [
        (3, True, 2), (3, False, None),
    ]
    assert pages[0]["items"][1] == {"path": "b.bin", "size": 2, "executable": True}  # type: ignore[index]


def test_diff_pages_rebuild_the_whole_diff(tmp_path: Path) -> None:
    base = _tree(tmp_path / "base", {"drop.py": (b"gone\n", 0o644), "text.py": (b"one\ntwo\n", 0o644)})
    candidate = _tree(
        tmp_path / "candidate",
        {"text.py": (b"one\ntwo\nthree", 0o644), "unicode\nname.py": ("π\n".encode(), 0o644)},
    )

    joined, pages = _diff_pages(base, candidate, limit=23)
    whole, single = _diff_pages(base, candidate, limit=payloads.MAX_CONTENT_PAGE_BYTES)

    assert len(pages) > 1 and len(single) == 1
    assert joined == whole
    assert all(page["total_bytes"] == len(joined) for page in pages)
    assert all((page["base_commit_oid"], page["candidate_commit_oid"]) == (_BASE, _CANDIDATE) for page in pages)
    assert '+++ "b/unicode\\nname.py"\n' in whole.decode()


def test_diff_preserves_modes_additions_deletions_and_binaries(tmp_path: Path) -> None:
    base = _tree(tmp_path / "base", {"drop.py": (b"gone\n", 0o644), "keep.py": (b"pass\n", 0o644)})
    candidate = _tree(
        tmp_path / "candidate",
        {
            "add.bin": (b"\x00\xffnew", 0o644),
            "keep.py": (b"pass\n", 0o755),
            "tail.txt": (b"no newline", 0o644),
        },
    )

    content = _diff_pages(base, candidate, limit=payloads.MAX_CONTENT_PAGE_BYTES)[0].decode()

    assert "--- /dev/null (binary; size=0)\n+++ b/add.bin (binary; size=5)\n" in content
    assert base64.b64encode(b"\x00\xffnew").decode() in content
    assert "mode add.bin: absent -> 100644\n" in content
    assert "--- a/drop.py\n+++ /dev/null\n" in content
    assert "mode drop.py: 100644 -> absent\n" in content
    assert "mode keep.py: 100644 -> 100755\n" in content
    assert "--- a/keep.py" not in content
    assert "+no newline\n\\ No newline at end of file\n" in content


def test_diff_without_a_base_adds_every_file(tmp_path: Path) -> None:
    candidate = _tree(tmp_path / "candidate", {"a.py": (b"two\n", 0o644)})

    page = payloads.candidate_diff_payload(
        None, candidate, candidate_commit_oid=_CANDIDATE, base_commit_oid=None,
        offset=0, limit=payloads.MAX_CONTENT_PAGE_BYTES,
    )

    assert page["base_commit_oid"] is None
    assert "--- /dev/null\n+++ b/a.py\n" in str(page["content"])
