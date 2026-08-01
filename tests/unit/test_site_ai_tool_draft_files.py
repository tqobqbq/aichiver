from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import tool_draft_files as draft_files
from webarchiver.site_ai.path_safety import PathSafetyError


def _context(root: Path, *, phase: str = "build") -> SimpleNamespace:
    return SimpleNamespace(phase=phase, package_path=str(root))


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _write_item(path: str, content: str, expected: str) -> dict[str, str]:
    return {
        "path": path,
        "content": content,
        "expected_sha256": expected,
    }


def _delete_item(path: str, content: str) -> dict[str, str]:
    return {"path": path, "expected_sha256": _digest(content)}


def test_list_and_batch_read_are_relative_bounded_and_paginated(tmp_path: Path) -> None:
    (tmp_path / "0.py").write_text("alpha", encoding="utf-8")
    (tmp_path / "0.codec.html").write_text("<p>codec</p>", encoding="utf-8")
    (tmp_path / "router.py").write_text("0123456789", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("secret", encoding="utf-8")
    context = _context(tmp_path)

    first = draft_files.list_draft_files(context, {"limit": 2})
    second = draft_files.list_draft_files(
        context,
        {"offset": first["next_offset"], "limit": 2},
    )

    assert first["total"] == 3
    assert [item["path"] for item in first["items"] + second["items"]] == [
        "0.codec.html",
        "0.py",
        "router.py",
    ]
    assert str(tmp_path) not in repr(first)
    assert first["items"][1]["sha256"] == _digest("alpha")

    result = draft_files.read_draft_files(
        context,
        {
            "files": [
                {"path": "0.codec.html", "max_chars": 64},
                {"path": "router.py", "offset": 2, "max_chars": 4},
            ]
        },
    )

    assert result["items"][0]["content"] == "<p>codec</p>"
    assert result["items"][1] == {
        "path": "router.py",
        "type": "router",
        "bytes": 10,
        "chars": 10,
        "sha256": _digest("0123456789"),
        "offset": 2,
        "content": "2345",
        "truncated": True,
        "next_offset": 6,
    }


def test_write_create_replace_and_compare_and_swap(tmp_path: Path) -> None:
    context = _context(tmp_path)
    created = draft_files.write_draft_files(
        context,
        {"files": [_write_item("0.py", "first", draft_files.ABSENT_SHA256)]},
    )
    assert created == {
        "status": "ok",
        "atomicity": "per_file",
        "items": [
            {
                "path": "0.py",
                "action": "created",
                "bytes": 5,
                "sha256": _digest("first"),
            }
        ],
    }

    replaced = draft_files.write_draft_files(
        context,
        {"files": [_write_item("0.py", "second", _digest("first"))]},
    )
    assert replaced["items"][0]["action"] == "replaced"
    assert (tmp_path / "0.py").read_text(encoding="utf-8") == "second"

    with pytest.raises(draft_files.DraftFileConflictError, match="reread"):
        draft_files.write_draft_files(
            context,
            {"files": [_write_item("0.py", "stale", _digest("first"))]},
        )
    assert (tmp_path / "0.py").read_text(encoding="utf-8") == "second"


def test_omitted_digest_is_create_only_and_cannot_replace(tmp_path: Path) -> None:
    context = _context(tmp_path)
    created = draft_files.write_draft_files(
        context,
        {"files": [{"path": "0.py", "content": "first"}]},
    )
    assert created["items"][0]["action"] == "created"

    with pytest.raises(draft_files.DraftFileConflictError, match="reread"):
        draft_files.write_draft_files(
            context,
            {"files": [{"path": "0.py", "content": "unguarded replacement"}]},
        )
    assert (tmp_path / "0.py").read_text(encoding="utf-8") == "first"


def test_batch_preflight_conflict_writes_nothing_and_leaves_no_temps(
    tmp_path: Path,
) -> None:
    (tmp_path / "0.py").write_text("zero", encoding="utf-8")
    (tmp_path / "1.py").write_text("one", encoding="utf-8")
    context = _context(tmp_path)

    with pytest.raises(draft_files.DraftFileConflictError):
        draft_files.write_draft_files(
            context,
            {
                "files": [
                    _write_item("0.py", "changed-zero", _digest("zero")),
                    _write_item("1.py", "changed-one", "0" * 64),
                ]
            },
        )

    assert (tmp_path / "0.py").read_text(encoding="utf-8") == "zero"
    assert (tmp_path / "1.py").read_text(encoding="utf-8") == "one"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["0.py", "1.py"]


def test_write_capability_preflight_rejects_create_without_leaving_files(
    tmp_path: Path,
) -> None:
    invalid = "def query_text(url):\n    return urlsplit(url).query\n"

    with pytest.raises(ValueError, match=r"parse_qs\(urlsplit\(url\)\[3\]\)"):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [_write_item("0.py", invalid, draft_files.ABSENT_SHA256)]},
        )

    assert list(tmp_path.iterdir()) == []


def test_write_preflight_rejects_variable_page_length_boundary_without_file(
    tmp_path: Path,
) -> None:
    invalid = "has_next_page = page_number * len(items) < total_count\n"

    with pytest.raises(ValueError, match="current-page length multiplied"):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [_write_item("0.py", invalid, draft_files.ABSENT_SHA256)]},
        )

    assert list(tmp_path.iterdir()) == []


def test_write_capability_preflight_rejects_batch_before_any_replacement(
    tmp_path: Path,
) -> None:
    crawler = "value = 1\n"
    router = "route = 2\n"
    (tmp_path / "0.py").write_text(crawler, encoding="utf-8")
    (tmp_path / "router.py").write_text(router, encoding="utf-8")

    with pytest.raises(ValueError, match="public script API helpers"):
        draft_files.write_draft_files(
            _context(tmp_path),
            {
                "files": [
                    _write_item("0.py", "value = 3\n", _digest(crawler)),
                    _write_item(
                        "router.py",
                        "def route_for(value):\n    return value._state\n",
                        _digest(router),
                    ),
                ]
            },
        )

    assert (tmp_path / "0.py").read_text(encoding="utf-8") == crawler
    assert (tmp_path / "router.py").read_text(encoding="utf-8") == router
    assert sorted(path.name for path in tmp_path.iterdir()) == ["0.py", "router.py"]


def test_write_capability_preflight_accepts_public_url_query_helper(
    tmp_path: Path,
) -> None:
    content = (
        "from urllib.parse import parse_qs, urlsplit\n\n"
        "def query_values(url):\n"
        "    return parse_qs(urlsplit(url)[3])\n"
    )

    result = draft_files.write_draft_files(
        _context(tmp_path),
        {"files": [_write_item("0.py", content, draft_files.ABSENT_SHA256)]},
    )

    assert result["items"][0]["action"] == "created"
    assert (tmp_path / "0.py").read_text(encoding="utf-8") == content


def test_write_capability_preflight_is_bound_to_open_draft_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = tmp_path / "draft"
    draft.mkdir()
    moved = tmp_path / "opened-draft"
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    original_stage = draft_files._stage_payload

    monkeypatch.setattr(draft_files.secrets, "token_hex", lambda _size: "fixed")

    def exchange_root(root_fd: int, path: str, payload: bytes) -> str:
        temporary = original_stage(root_fd, path, payload)
        draft.rename(moved)
        draft.symlink_to(replacement, target_is_directory=True)
        (replacement / temporary).write_text("value = 1\n", encoding="utf-8")
        return temporary

    monkeypatch.setattr(draft_files, "_stage_payload", exchange_root)
    invalid = "def query_text(url):\n    return urlsplit(url).query\n"

    with pytest.raises(ValueError, match=r"parse_qs\(urlsplit\(url\)\[3\]\)"):
        draft_files.write_draft_files(
            _context(draft),
            {"files": [_write_item("0.py", invalid, draft_files.ABSENT_SHA256)]},
        )

    assert sorted(path.name for path in moved.iterdir()) == []
    assert (replacement / ".0.py.fixed").read_text(encoding="utf-8") == "value = 1\n"


def test_delete_paired_files_uses_exact_hashes_and_relative_results(
    tmp_path: Path,
) -> None:
    crawler = "crawler\n"
    codec = "<p>codec</p>\n"
    (tmp_path / "0.py").write_text(crawler, encoding="utf-8")
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")

    result = draft_files.delete_draft_files(
        _context(tmp_path),
        {"files": [_delete_item("0.py", crawler), _delete_item("0.codec.html", codec)]},
    )

    assert result == {
        "status": "ok",
        "atomicity": "batch_preflight",
        "deleted_count": 2,
        "items": [
            {"path": "0.py", "sha256": _digest(crawler)},
            {"path": "0.codec.html", "sha256": _digest(codec)},
        ],
    }
    assert list(tmp_path.iterdir()) == []
    assert str(tmp_path) not in repr(result)


@pytest.mark.parametrize("path", ["1.py", "1.codec.html", "router.py", "plans.py"])
def test_delete_allows_one_orphan_or_special_file(tmp_path: Path, path: str) -> None:
    content = f"content for {path}\n"
    (tmp_path / path).write_text(content, encoding="utf-8")

    result = draft_files.delete_draft_files(
        _context(tmp_path),
        {"files": [_delete_item(path, content)]},
    )

    assert result["deleted_count"] == 1
    assert result["items"][0]["path"] == path
    assert not (tmp_path / path).exists()


def test_delete_bad_hash_or_missing_pair_leaves_every_file_intact(
    tmp_path: Path,
) -> None:
    crawler = "crawler\n"
    codec = "codec\n"
    (tmp_path / "0.py").write_text(crawler, encoding="utf-8")
    (tmp_path / "0.codec.html").write_text(codec, encoding="utf-8")

    with pytest.raises(draft_files.DraftFileConflictError, match="reread"):
        draft_files.delete_draft_files(
            _context(tmp_path),
            {
                "files": [
                    _delete_item("0.py", crawler),
                    {"path": "0.codec.html", "expected_sha256": "0" * 64},
                ]
            },
        )
    assert (tmp_path / "0.py").read_text(encoding="utf-8") == crawler
    assert (tmp_path / "0.codec.html").read_text(encoding="utf-8") == codec

    with pytest.raises(ValueError, match="deleted together"):
        draft_files.delete_draft_files(
            _context(tmp_path),
            {"files": [_delete_item("0.py", crawler)]},
        )
    assert (tmp_path / "0.py").read_text(encoding="utf-8") == crawler
    assert (tmp_path / "0.codec.html").read_text(encoding="utf-8") == codec


def test_delete_symlink_or_nonregular_batch_member_leaves_valid_file_intact(
    tmp_path: Path,
) -> None:
    router = "router\n"
    outside = tmp_path / "outside"
    outside.write_text("outside-secret", encoding="utf-8")
    (tmp_path / "router.py").write_text(router, encoding="utf-8")
    (tmp_path / "1.py").symlink_to(outside)

    with pytest.raises(PathSafetyError, match="symlink"):
        draft_files.delete_draft_files(
            _context(tmp_path),
            {
                "files": [
                    _delete_item("router.py", router),
                    _delete_item("1.py", "outside-secret"),
                ]
            },
        )
    assert (tmp_path / "router.py").read_text(encoding="utf-8") == router
    assert (tmp_path / "1.py").is_symlink()
    assert outside.read_text(encoding="utf-8") == "outside-secret"

    (tmp_path / "1.py").unlink()
    (tmp_path / "1.py").mkdir()
    with pytest.raises(PathSafetyError, match="regular"):
        draft_files.delete_draft_files(
            _context(tmp_path),
            {
                "files": [
                    _delete_item("router.py", router),
                    _delete_item("1.py", "irrelevant"),
                ]
            },
        )
    assert (tmp_path / "router.py").read_text(encoding="utf-8") == router
    assert (tmp_path / "1.py").is_dir()


def test_delete_mixed_valid_and_missing_batch_member_deletes_nothing(
    tmp_path: Path,
) -> None:
    router = "router\n"
    (tmp_path / "router.py").write_text(router, encoding="utf-8")

    with pytest.raises(draft_files.DraftFileConflictError, match="reread"):
        draft_files.delete_draft_files(
            _context(tmp_path),
            {
                "files": [
                    _delete_item("router.py", router),
                    {"path": "plans.py", "expected_sha256": "1" * 64},
                ]
            },
        )

    assert (tmp_path / "router.py").read_text(encoding="utf-8") == router


@pytest.mark.parametrize(
    "files",
    [
        [{"path": "../router.py", "expected_sha256": "0" * 64}],
        [
            {"path": "router.py", "expected_sha256": "0" * 64},
            {"path": "router.py", "expected_sha256": "0" * 64},
        ],
        [{"path": "router.py", "expected_sha256": draft_files.ABSENT_SHA256}],
        [{"path": "notes.md", "expected_sha256": "0" * 64}],
    ],
)
def test_delete_rejects_unsafe_duplicate_or_nonexact_requests_without_mutation(
    tmp_path: Path,
    files: list[dict[str, str]],
) -> None:
    (tmp_path / "router.py").write_text("router\n", encoding="utf-8")

    with pytest.raises(ValueError):
        draft_files.delete_draft_files(_context(tmp_path), {"files": files})

    assert (tmp_path / "router.py").read_text(encoding="utf-8") == "router\n"


@pytest.mark.parametrize(
    "path",
    [
        "/tmp/0.py",
        "../0.py",
        "nested/0.py",
        "router.codec.html",
        "notes.md",
        "01.py",
        "0.codec.html",
    ],
)
def test_write_rejects_noncanonical_or_non_python_paths(
    tmp_path: Path,
    path: str,
) -> None:
    with pytest.raises(ValueError):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [_write_item(path, "payload", draft_files.ABSENT_SHA256)]},
        )


def test_read_and_root_symlinks_are_rejected_without_exposing_target(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text("outside-secret", encoding="utf-8")
    draft = tmp_path / "draft"
    draft.mkdir()
    (draft / "0.py").symlink_to(outside)

    with pytest.raises(PathSafetyError, match="symlink") as file_error:
        draft_files.read_draft_files(
            _context(draft),
            {"files": [{"path": "0.py"}]},
        )
    assert str(outside) not in str(file_error.value)

    linked_root = tmp_path / "linked-draft"
    linked_root.symlink_to(draft, target_is_directory=True)
    with pytest.raises(PathSafetyError, match="not safe") as root_error:
        draft_files.list_draft_files(_context(linked_root), {})
    assert str(linked_root) not in str(root_error.value)


def test_temporary_name_collision_is_never_followed_or_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside = tmp_path / "outside"
    outside.write_text("outside-secret", encoding="utf-8")
    collision = tmp_path / ".0.py.fixed"
    collision.symlink_to(outside)
    monkeypatch.setattr(draft_files.secrets, "token_hex", lambda _size: "fixed")

    with pytest.raises(FileExistsError, match="allocate"):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [_write_item("0.py", "new", draft_files.ABSENT_SHA256)]},
        )

    assert collision.is_symlink()
    assert outside.read_text(encoding="utf-8") == "outside-secret"


def test_failed_batch_staging_removes_only_its_own_temporary_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = draft_files._stage_payload
    calls = 0

    def fail_second(root_fd: int, path: str, payload: bytes) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("synthetic stage failure")
        return original(root_fd, path, payload)

    monkeypatch.setattr(draft_files, "_stage_payload", fail_second)
    with pytest.raises(OSError, match="synthetic"):
        draft_files.write_draft_files(
            _context(tmp_path),
            {
                "files": [
                    _write_item("0.py", "zero", draft_files.ABSENT_SHA256),
                    _write_item("1.py", "one", draft_files.ABSENT_SHA256),
                ]
            },
        )

    assert list(tmp_path.iterdir()) == []


def test_limits_phase_and_missing_draft_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="active build"):
        draft_files.list_draft_files(_context(tmp_path, phase="select"), {})
    with pytest.raises(FileNotFoundError, match="unavailable") as error:
        draft_files.list_draft_files(_context(tmp_path / "missing"), {})
    assert str(tmp_path) not in str(error.value)

    oversized = "x" * (draft_files.DRAFT_FILE_WRITE_MAX_BYTES + 1)
    with pytest.raises(ValueError, match="byte write limit"):
        draft_files.write_draft_files(
            _context(tmp_path),
            {"files": [_write_item("0.py", oversized, draft_files.ABSENT_SHA256)]},
        )

    (tmp_path / "0.py").write_bytes(
        b"x" * (draft_files.DRAFT_FILE_MAX_BYTES + 1)
    )
    with pytest.raises(ValueError, match="byte read limit"):
        draft_files.read_draft_files(
            _context(tmp_path),
            {"files": [{"path": "0.py"}]},
        )
