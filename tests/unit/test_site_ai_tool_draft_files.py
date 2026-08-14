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
    assert all(item["start_line"] == item["end_line"] == 1 for item in result["items"])


def test_line_centered_read_handles_unicode_crlf_and_exact_metadata(
    tmp_path: Path,
) -> None:
    lines = [f"line {number:02d} café 🙂\r\n" for number in range(1, 51)]
    source = "".join(lines)
    (tmp_path / "module.py").write_bytes(source.encode("utf-8"))

    centered = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "module.py",
                    "line": 25,
                    "context_lines": 2,
                    "max_chars": 1_000,
                }
            ]
        },
    )["items"][0]
    expected = "".join(lines[22:27])
    expected_offset = len("".join(lines[:22]))

    assert centered["content"] == expected
    assert centered["offset"] == expected_offset
    assert centered["start_line"] == 23
    assert centered["end_line"] == 27
    assert centered["next_offset"] == expected_offset + len(expected)
    assert centered["sha256"] == _digest(source)
    assert centered["bytes"] == len(source.encode("utf-8"))
    assert centered["chars"] == len(source)

    offset_page = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "module.py",
                    "offset": expected_offset,
                    "max_chars": len(expected),
                }
            ]
        },
    )["items"][0]
    assert offset_page["content"] == expected
    assert offset_page["start_line"] == 23
    assert offset_page["end_line"] == 27
    assert offset_page["sha256"] == centered["sha256"]


def test_line_centered_read_defaults_to_twenty_lines_on_each_side(
    tmp_path: Path,
) -> None:
    lines = [f"line {number}\n" for number in range(1, 51)]
    (tmp_path / "module.py").write_text("".join(lines), encoding="utf-8")

    item = draft_files.read_draft_files(
        _context(tmp_path),
        {"files": [{"path": "module.py", "line": 25}]},
    )["items"][0]

    assert item["content"] == "".join(lines[4:45])
    assert item["start_line"] == 5
    assert item["end_line"] == 45


def test_symbol_centered_read_finds_unique_python_definitions(tmp_path: Path) -> None:
    lines = [
        "class Container:\n",
        "    async def fetch(self):\n",
        "        return None\n",
        "\n",
        "def trial_shape_complete(value):\n",
        "    return bool(value)\n",
    ]
    source = "".join(lines)
    (tmp_path / "storage.py").write_text(source, encoding="utf-8")

    function = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "storage.py",
                    "symbol": "trial_shape_complete",
                    "context_lines": 1,
                    "max_chars": 1_000,
                }
            ]
        },
    )["items"][0]
    method = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "storage.py",
                    "symbol": "fetch",
                    "context_lines": 1,
                    "max_chars": 1_000,
                }
            ]
        },
    )["items"][0]
    container = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "storage.py",
                    "symbol": "Container",
                    "context_lines": 1,
                    "max_chars": 1_000,
                }
            ]
        },
    )["items"][0]

    assert "def trial_shape_complete" in function["content"]
    assert function["start_line"] == 4
    assert function["end_line"] == 6
    assert "async def fetch" in method["content"]
    assert method["start_line"] == 1
    assert method["end_line"] == 3
    assert "class Container" in container["content"]
    assert container["start_line"] == 1
    assert container["end_line"] == 2
    assert function["sha256"] == method["sha256"] == container["sha256"] == _digest(source)


@pytest.mark.parametrize(
    ("path", "source", "symbol", "error_type", "message"),
    [
        (
            "module.txt",
            "def target():\n    pass\n",
            "target",
            ValueError,
            "symbol-centered reads require a Python file",
        ),
        (
            "module.py",
            "def broken(:\n",
            "broken",
            ValueError,
            "draft Python file could not be parsed",
        ),
        (
            "module.py",
            "def present():\n    pass\n",
            "missing",
            FileNotFoundError,
            "draft symbol does not exist in the file",
        ),
        (
            "module.py",
            "def duplicate():\n    pass\ndef duplicate():\n    pass\n",
            "duplicate",
            ValueError,
            "draft symbol is ambiguous in the file",
        ),
    ],
)
def test_symbol_centered_read_fails_closed_without_source_values(
    tmp_path: Path,
    path: str,
    source: str,
    symbol: str,
    error_type: type[Exception],
    message: str,
) -> None:
    (tmp_path / path).write_text(source, encoding="utf-8")

    with pytest.raises(error_type) as caught:
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": path, "symbol": symbol, "context_lines": 1}]},
        )

    assert str(caught.value) == message
    assert source not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_symbol_centered_read_has_a_separate_source_byte_limit(
    tmp_path: Path,
) -> None:
    prefix = b"def target():\n    return True\n#"
    at_limit = prefix + b"x" * (
        draft_files.DRAFT_FILE_SYMBOL_MAX_BYTES - len(prefix)
    )
    assert len(at_limit) == draft_files.DRAFT_FILE_SYMBOL_MAX_BYTES
    (tmp_path / "module.py").write_bytes(at_limit)

    accepted = draft_files.read_draft_files(
        _context(tmp_path),
        {"files": [{"path": "module.py", "symbol": "target"}]},
    )["items"][0]
    assert accepted["content"].startswith("def target():")

    payload = at_limit + b"x"
    assert len(payload) <= draft_files.DRAFT_FILE_MAX_BYTES
    (tmp_path / "module.py").write_bytes(payload)

    with pytest.raises(ValueError) as caught:
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "module.py", "symbol": "target"}]},
        )

    assert str(caught.value) == (
        "draft Python file exceeds the symbol-analysis byte limit"
    )
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None

    ordinary = draft_files.read_draft_files(
        _context(tmp_path),
        {"files": [{"path": "module.py", "offset": 0, "max_chars": 32}]},
    )["items"][0]
    assert ordinary["content"].startswith("def target():")
    assert ordinary["truncated"] is True


def test_symbol_centered_read_caps_ast_nodes_without_source_in_error(
    tmp_path: Path,
) -> None:
    source = "def target():\n    return True\n" + "x = 0\n" * 13_000
    payload = source.encode("utf-8")
    assert len(payload) < draft_files.DRAFT_FILE_SYMBOL_MAX_BYTES
    (tmp_path / "module.py").write_bytes(payload)

    with pytest.raises(ValueError) as caught:
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "module.py", "symbol": "target"}]},
        )

    assert str(caught.value) == (
        "draft Python file exceeds the symbol-analysis node limit"
    )
    assert source not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_symbol_centered_read_does_not_treat_assignment_as_definition(
    tmp_path: Path,
) -> None:
    (tmp_path / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n",
        encoding="utf-8",
    )

    with pytest.raises(FileNotFoundError) as caught:
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "lifecycle.py", "symbol": "LIMITS"}]},
        )

    assert str(caught.value) == "draft symbol does not exist in the file"


def test_line_centered_character_cap_keeps_the_target_line(
    tmp_path: Path,
) -> None:
    lines = [f"before-{number}-" + "x" * 80 + "\n" for number in range(4)]
    lines += ["TARGET = 'kept'\n"]
    lines += [f"after-{number}-" + "y" * 80 + "\n" for number in range(4)]
    (tmp_path / "module.py").write_text("".join(lines), encoding="utf-8")

    item = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {
                    "path": "module.py",
                    "line": 5,
                    "context_lines": 4,
                    "max_chars": 80,
                }
            ]
        },
    )["items"][0]

    assert len(item["content"]) == 80
    assert "TARGET = 'kept'" in item["content"]
    assert item["start_line"] < 5 < item["end_line"]


@pytest.mark.parametrize(
    "file_item",
    [
        {"path": "module.py", "line": 1, "offset": 0},
        {"path": "module.py", "symbol": "target", "offset": 0},
        {"path": "module.py", "symbol": "target", "line": 1},
        {"path": "module.py", "context_lines": 1},
        {"path": "module.py", "line": 0},
        {"path": "module.py", "line": True},
        {"path": "module.py", "line": None},
        {"path": "module.py", "line": 1, "context_lines": 0},
        {"path": "module.py", "line": 1, "context_lines": 201},
        {"path": "module.py", "line": 1, "context_lines": None},
        {"path": "module.py", "symbol": "target()"},
        {"path": "module.py", "symbol": True},
    ],
)
def test_line_centered_read_rejects_invalid_or_mixed_arguments(
    tmp_path: Path,
    file_item: dict[str, object],
) -> None:
    (tmp_path / "module.py").write_text("one\ntwo\n", encoding="utf-8")

    with pytest.raises(ValueError):
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [file_item]},
        )


def test_line_centered_read_handles_file_boundaries(tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text("one\r\ntwo", encoding="utf-8")
    (tmp_path / "empty.py").write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="outside the draft file range"):
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "module.py", "line": 3}]},
        )

    empty = draft_files.read_draft_files(
        _context(tmp_path),
        {"files": [{"path": "empty.py", "line": 1}]},
    )["items"][0]
    assert empty["content"] == ""
    assert empty["offset"] == 0
    assert empty["start_line"] == empty["end_line"] == 1
    assert empty["next_offset"] is None


@pytest.mark.parametrize(("count", "expected_chars"), [(2, 12_000), (3, 8_000)])
def test_read_default_limits_fairly_share_aggregate_budget(
    tmp_path: Path,
    count: int,
    expected_chars: int,
) -> None:
    names = [f"{index}.py" for index in range(count)]
    for name in names:
        (tmp_path / name).write_text("x" * 20_000, encoding="utf-8")

    result = draft_files.read_draft_files(
        _context(tmp_path),
        {"files": [{"path": name} for name in names]},
    )
    assert [len(item["content"]) for item in result["items"]] == [
        expected_chars
    ] * count
    assert all(item["truncated"] is True for item in result["items"])
    assert sum(len(item["content"]) for item in result["items"]) == 24_000


def test_read_mixed_limits_charge_explicit_before_default_shares(
    tmp_path: Path,
) -> None:
    for name in ("a.py", "explicit.py", "b.py"):
        (tmp_path / name).write_text("x" * 20_000, encoding="utf-8")

    result = draft_files.read_draft_files(
        _context(tmp_path),
        {
            "files": [
                {"path": "a.py"},
                {"path": "explicit.py", "max_chars": 6_001},
                {"path": "b.py"},
            ]
        },
    )

    assert [len(item["content"]) for item in result["items"]] == [
        9_000,
        6_001,
        8_999,
    ]


def test_read_explicit_limits_over_aggregate_budget_fail_closed(
    tmp_path: Path,
) -> None:
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="aggregate character limit"):
        draft_files.read_draft_files(
            _context(tmp_path),
            {
                "files": [
                    {"path": "a.py", "line": 1, "max_chars": 12_001},
                    {"path": "b.py", "max_chars": 12_000},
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
    source = "first\nsame\nsame\n"
    path = tmp_path / "module.py"
    path.write_text(source, encoding="utf-8")
    context = _context(tmp_path)

    with pytest.raises(
        draft_files.DraftFileConflictError,
        match="exactly once",
    ) as ambiguous:
        draft_files.patch_draft_files(
            context,
            {
                "files": [
                    {
                        "path": "module.py",
                        "expected_sha256": _digest(source),
                        "replacements": [
                            {"old": "first", "new": "changed-first"},
                            {"old": "same", "new": "changed"},
                        ],
                    }
                ]
            },
        )
    assert ambiguous.value.reason_code == "replacement_cardinality_mismatch"
    assert ambiguous.value.path == "module.py"
    assert ambiguous.value.replacement_index == 1
    assert ambiguous.value.match_count == 2

    with pytest.raises(draft_files.DraftFileConflictError) as missing:
        draft_files.patch_draft_files(
            context,
            {
                "files": [
                    {
                        "path": "module.py",
                        "expected_sha256": _digest(source),
                        "replacements": [
                            {"old": "not-present", "new": "changed"}
                        ],
                    }
                ]
            },
        )
    assert missing.value.replacement_index == 0
    assert missing.value.match_count == 0

    with pytest.raises(
        draft_files.DraftFileConflictError,
        match="changed",
    ) as stale:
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
    assert stale.value.reason_code == "digest_mismatch"
    assert stale.value.path == "module.py"

    assert path.read_text(encoding="utf-8") == source


@pytest.mark.parametrize(
    ("replacement_index", "match_count"),
    (
        (True, 1),
        (-1, 1),
        (draft_files.DRAFT_FILE_PATCH_MAX_REPLACEMENTS, 1),
        (0, True),
        (0, -1),
        (0, draft_files.DRAFT_FILE_PATCH_MAX_MATCH_COUNT + 1),
    ),
)
def test_patch_conflict_rejects_unbounded_or_non_integer_details(
    replacement_index: object,
    match_count: object,
) -> None:
    with pytest.raises(ValueError, match="bounded integer details"):
        draft_files.DraftFileConflictError(
            "fixed safe message",
            reason_code="replacement_cardinality_mismatch",
            path="module.py",
            replacement_index=replacement_index,  # type: ignore[arg-type]
            match_count=match_count,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("reason_code", (None, "digest_mismatch"))
def test_patch_conflict_details_require_cardinality_reason(
    reason_code: str | None,
) -> None:
    with pytest.raises(ValueError, match="cardinality conflict reason"):
        draft_files.DraftFileConflictError(
            "fixed safe message",
            reason_code=reason_code,
            path="module.py" if reason_code is not None else None,
            replacement_index=0,
            match_count=1,
        )


def test_patch_rejects_identical_old_and_new_with_actionable_index(
    tmp_path: Path,
) -> None:
    source = "first\nsecond\n"
    path = tmp_path / "module.py"
    path.write_text(source, encoding="utf-8")

    with pytest.raises(
        ValueError,
        match=(
            r"replacement\[1\] old and new must differ; "
            r"change new or remove that replacement"
        ),
    ):
        draft_files.patch_draft_files(
            _context(tmp_path),
            {
                "files": [
                    {
                        "path": "module.py",
                        "expected_sha256": _digest(source),
                        "replacements": [
                            {"old": "first", "new": "changed"},
                            {"old": "second", "new": "second"},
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
            {"files": [{"path": "link.txt", "line": 1}]},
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
            {"files": [{"path": "fixture.bin", "line": 1}]},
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
