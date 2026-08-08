from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import tool_draft_files as draft_files
from webarchiver.site_ai.path_safety import PathSafetyError


def _context(root: Path, *, phase: str = "build") -> SimpleNamespace:
    return SimpleNamespace(package_path=str(root), phase=phase)


def _digest(value: bytes | str) -> str:
    payload = value.encode() if isinstance(value, str) else value
    return hashlib.sha256(payload).hexdigest()


def test_recursive_list_and_read_support_arbitrary_package_files(tmp_path: Path) -> None:
    (tmp_path / "router.py").write_text("def run(ctx, request):\n    return None\n")
    (tmp_path / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n"
        "def prepare(ctx): pass\n"
        "def trial(ctx): pass\n"
    )
    (tmp_path / "parsers").mkdir()
    (tmp_path / "parsers" / "article.py").write_text("VALUE = 'article'\n")
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "article.html").write_text("<article>{{ body }}</article>")
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "sample.json").write_text('{"ok":true}')

    listed = draft_files.list_draft_files(_context(tmp_path), {"limit": 20})
    assert [item["path"] for item in listed["items"]] == [
        "fixtures/sample.json",
        "lifecycle.py",
        "parsers/article.py",
        "router.py",
        "templates/article.html",
    ]
    assert {item["type"] for item in listed["items"]} == {
        "file",
        "lifecycle",
        "python",
        "router",
    }
    assert all(not str(item["path"]).startswith(str(tmp_path)) for item in listed["items"])

    result = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {"path": "templates/article.html", "max_chars": 9},
                {"path": "parsers/article.py", "offset": 8, "max_chars": 9},
            ]
        },
    )
    assert result["items"][0]["content"] == "<article>"
    assert result["items"][0]["truncated"] is True
    assert result["items"][1]["content"] == "'article'"
    assert all(item["sha256"] for item in result["items"])


def test_read_aggregate_limit_counts_actual_returned_chars(tmp_path: Path) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x", encoding="utf-8")

    small = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {"path": name, "max_chars": 24_000}
                for name in ("a.py", "b.py", "c.py")
            ]
        },
    )
    assert [item["content"] for item in small["items"]] == ["x", "x", "x"]

    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text("x" * 12_000, encoding="utf-8")
    with pytest.raises(ValueError, match="aggregate character limit"):
        draft_files.read_draft_files(
            _context(tmp_path),
            {
                "files": [
                    {"path": name, "max_chars": 24_000}
                    for name in ("a.py", "b.py", "c.py")
                ]
            },
        )


def test_write_creates_nested_files_and_replaces_with_cas(tmp_path: Path) -> None:
    context = _context(tmp_path)
    created = draft_files.write_draft_files(
        context,
        {
            "files": [
                {"path": "router.py", "content": "def run(ctx, request): return None\n"},
                {"path": "internal/http/client.py", "content": "VALUE = 1\n"},
                {"path": "templates/page.codec.html", "content": "<p>{{ value }}</p>"},
                {"path": "notes.md", "content": "implementation note"},
            ]
        },
    )
    assert [item["action"] for item in created["items"]] == [
        "created",
        "created",
        "created",
        "created",
    ]
    assert (tmp_path / "internal/http/client.py").read_text() == "VALUE = 1\n"
    assert (tmp_path / "templates/page.codec.html").is_file()

    old = _digest("VALUE = 1\n")
    replaced = draft_files.write_draft_files(
        context,
        {
            "files": [
                {
                    "path": "internal/http/client.py",
                    "content": "VALUE = 2\n",
                    "expected_sha256": old,
                }
            ]
        },
    )
    assert replaced["items"][0]["action"] == "replaced"
    assert (tmp_path / "internal/http/client.py").read_text() == "VALUE = 2\n"

    with pytest.raises(draft_files.DraftFileConflictError):
        draft_files.write_draft_files(
            context,
            {
                "files": [
                    {
                        "path": "internal/http/client.py",
                        "content": "VALUE = 3\n",
                        "expected_sha256": old,
                    }
                ]
            },
        )
    assert (tmp_path / "internal/http/client.py").read_text() == "VALUE = 2\n"


def test_patch_applies_ordered_unique_replacements_with_cas(tmp_path: Path) -> None:
    source = "alpha = 1\nbeta = alpha + 1\n"
    path = tmp_path / "module.py"
    path.write_text(source, encoding="utf-8")

    result = draft_files.patch_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "module.py",
                    "expected_sha256": _digest(source),
                    "replacements": [
                        {"old": "alpha = 1", "new": "alpha = 2"},
                        {
                            "old": "beta = alpha + 1",
                            "new": "beta = alpha + 2",
                        },
                    ],
                }
            ]
        },
    )

    assert result["mode"] == "ordered_exact_replacements"
    assert result["items"][0]["action"] == "patched"
    assert path.read_text(encoding="utf-8") == (
        "alpha = 2\nbeta = alpha + 2\n"
    )


def test_patch_rejects_stale_or_ambiguous_replacements_without_writing(
    tmp_path: Path,
) -> None:
    source = "same\nsame\n"
    path = tmp_path / "module.py"
    path.write_text(source, encoding="utf-8")
    context = _context(tmp_path)

    with pytest.raises(draft_files.DraftFileConflictError, match="unique"):
        draft_files.patch_draft_files(
            context,
            {
                "files": [
                    {
                        "path": "module.py",
                        "expected_sha256": _digest(source),
                        "replacements": [{"old": "same", "new": "changed"}],
                    }
                ]
            },
        )
    with pytest.raises(draft_files.DraftFileConflictError, match="changed"):
        draft_files.patch_draft_files(
            context,
            {
                "files": [
                    {
                        "path": "module.py",
                        "expected_sha256": "0" * 64,
                        "replacements": [
                            {"old": "same\nsame", "new": "changed"}
                        ],
                    }
                ]
            },
        )

    assert path.read_text(encoding="utf-8") == source

def test_codec_like_and_python_files_are_independent(tmp_path: Path) -> None:
    crawler = tmp_path / "custom_name.py"
    codec = tmp_path / "custom_name.codec.html"
    crawler.write_text("VALUE = 1\n")
    codec.write_text("<p>value</p>")

    result = draft_files.delete_draft_files(
        _context(tmp_path),
        {"files": [{"path": "custom_name.py", "expected_sha256": _digest("VALUE = 1\n")}]},
    )
    assert result["deleted_count"] == 1
    assert not crawler.exists()
    assert codec.is_file()


def test_delete_batch_preflight_prevents_partial_deletion(tmp_path: Path) -> None:
    (tmp_path / "one.txt").write_text("one")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "two.txt").write_text("two")

    with pytest.raises(draft_files.DraftFileConflictError):
        draft_files.delete_draft_files(
            _context(tmp_path),
            {
                "files": [
                    {"path": "one.txt", "expected_sha256": _digest("one")},
                    {"path": "nested/two.txt", "expected_sha256": "0" * 64},
                ]
            },
        )
    assert (tmp_path / "one.txt").is_file()
    assert (tmp_path / "nested/two.txt").is_file()


@pytest.mark.parametrize(
    "path",
    [
        "/absolute.py",
        "../escape.py",
        "nested/../escape.py",
        "./router.py",
        "nested\\windows.py",
        ".git/config",
        "pkg/__pycache__/module.py",
        "pkg/module.pyc",
    ],
)
def test_all_operations_reject_unsafe_or_unpublishable_paths(
    tmp_path: Path,
    path: str,
) -> None:
    with pytest.raises(ValueError):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [{"path": path, "content": "x"}]},
        )


def test_symlink_and_non_regular_entries_fail_closed(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-authoring.txt"
    outside.write_text("secret")
    (tmp_path / "link.txt").symlink_to(outside)
    with pytest.raises(PathSafetyError, match="symlink"):
        draft_files.list_draft_files(_context(tmp_path), {})
    with pytest.raises(PathSafetyError):
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "link.txt"}]},
        )


def test_nested_symlink_parent_cannot_escape_root(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside-authoring-dir"
    outside.mkdir(exist_ok=True)
    (tmp_path / "nested").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSafetyError):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [{"path": "nested/escape.py", "content": "x = 1\n"}]},
        )
    assert not (outside / "escape.py").exists()


def test_binary_existing_file_can_be_listed_but_not_misdecoded(tmp_path: Path) -> None:
    (tmp_path / "fixture.bin").write_bytes(b"\xff\x00")
    listed = draft_files.list_draft_files(_context(tmp_path), {})
    assert listed["items"][0]["sha256"] == _digest(b"\xff\x00")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "fixture.bin"}]},
        )


def test_tools_require_an_active_build_context(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="active build draft"):
        draft_files.list_draft_files(_context(tmp_path, phase="review"), {})
    with pytest.raises(ValueError, match="active build draft"):
        draft_files.list_draft_files(SimpleNamespace(phase="build"), {})


def test_invalid_batch_has_no_temp_files_or_partial_writes(tmp_path: Path) -> None:
    (tmp_path / "existing.txt").write_text("old")
    with pytest.raises(draft_files.DraftFileConflictError):
        draft_files.write_draft_files(
            _context(tmp_path),
            {
                "files": [
                    {"path": "new/deep/file.txt", "content": "new"},
                    {"path": "existing.txt", "content": "bad"},
                ]
            },
        )
    assert not (tmp_path / "new").exists()
    assert (tmp_path / "existing.txt").read_text() == "old"
    assert not list(tmp_path.rglob(".draft-*.tmp"))


def test_duplicate_paths_and_invalid_hashes_are_rejected(tmp_path: Path) -> None:
    context = _context(tmp_path)
    with pytest.raises(ValueError, match="duplicate"):
        draft_files.write_draft_files(
            context,
            {
                "files": [
                    {"path": "same.txt", "content": "one"},
                    {"path": "same.txt", "content": "two"},
                ]
            },
        )
    with pytest.raises(ValueError, match="expected_sha256"):
        draft_files.write_draft_files(
            context,
            {
                "files": [
                    {"path": "same.txt", "content": "one", "expected_sha256": "BAD"}
                ]
            },
        )
