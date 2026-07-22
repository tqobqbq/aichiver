from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from webarchiver.site_ai.agent_reference import (
    build_agent_reference_tree,
    list_reference_files,
    read_reference_file,
)
from webarchiver.site_ai.path_safety import PathSafetyError


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def test_reference_tree_is_allowlisted_and_fingerprinted(tmp_path: Path) -> None:
    first = build_agent_reference_tree(
        _repo_root(),
        tmp_path / "reference-1",
    )
    second = build_agent_reference_tree(
        _repo_root(),
        tmp_path / "reference-2",
    )

    assert first["profile"] == "webarchiver-site-ai-agent-reference-v8"
    assert first["sha256"] == second["sha256"]
    assert first["files"] == second["files"]
    files = {str(row["path"]) for row in first["files"]}
    assert "scripts/__init__.py" in files
    assert "scripts/system/__init__.py" in files
    # Prompt aliases and the host control envelope are compatibility surfaces.
    # Exposing either would teach an autonomous model the retired protocol.
    assert "src/webarchiver/site_ai/agent_prompts.py" not in files
    assert "src/webarchiver/site_ai/agent_lease.py" not in files
    assert "AGENT_REFERENCE.md" in files
    assert all("__pycache__" not in path for path in files)
    assert all(not path.endswith((".pyc", ".pyo")) for path in files)
    assert all(
        not any(
            marker in path
            for marker in (
                ".artifacts",
                "scripts/site_packages",
                "benchmark_site_ai_codex.py",
                ".codex",
            )
        )
        for path in files
    )
    assert int(first["file_count"]) == len(files)

    target = Path(str(first["root"]))
    assert (target / "AGENT_REFERENCE.md").is_file()
    assert "do not inspect parent directories" in (
        target / "AGENT_REFERENCE.md"
    ).read_text(encoding="utf-8")
    reference_readme = (target / "AGENT_REFERENCE.md").read_text(encoding="utf-8")
    assert "Progressive entrypoints" in reference_readme
    assert "Implementation escape hatches" in reference_readme
    assert "active_plan_public_api" in reference_readme
    assert "execution_assertions" in reference_readme
    assert "codec_governance" in reference_readme
    assert "codec parser/runtime internals" in reference_readme
    copied_text = "\n".join(
        (target / path).read_text(encoding="utf-8", errors="ignore")
        for path in sorted(files)
    )
    assert re.search(r"(?<![A-Za-z0-9_])mission(?![A-Za-z0-9_])", copied_text, re.IGNORECASE) is None
    assert "pixiv" not in copied_text.casefold()
    assert "マリア様がみてる" not in copied_text
    assert "beachaudio" not in copied_text.casefold()
    assert "20171" not in copied_text
    assert "legacy staged driver" not in copied_text.casefold()
    assert "request_restart" not in copied_text
    assert "ControlEnvelope" not in copied_text
    for root, dirs, names in os.walk(target):
        assert not any(Path(root, name).is_symlink() for name in (*dirs, *names))


def test_reference_tree_rejects_non_empty_destination(tmp_path: Path) -> None:
    destination = tmp_path / "reference"
    destination.mkdir()
    (destination / "unexpected.txt").write_text("do not overwrite", encoding="utf-8")

    with pytest.raises(ValueError, match="not empty"):
        build_agent_reference_tree(_repo_root(), destination)


def test_reference_tree_rejects_symlinks_inside_allowlisted_directories(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    runtime_dir = source / "src" / "webarchiver" / "script_runtime"
    runtime_dir.mkdir(parents=True)
    secret = tmp_path / "secret.py"
    secret.write_text("SECRET = True\n", encoding="utf-8")
    os.symlink(secret, runtime_dir / "leak.py")

    with pytest.raises(PathSafetyError, match="contains a symlink"):
        build_agent_reference_tree(source, tmp_path / "reference")


def test_reference_tree_skips_symlinked_allowlist_files(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    script_dir = source / "scripts" / "system"
    script_dir.mkdir(parents=True)
    secret = tmp_path / "secret.py"
    secret.write_text("SECRET = True\n", encoding="utf-8")
    os.symlink(secret, script_dir / "script_base.py")

    result = build_agent_reference_tree(source, tmp_path / "reference")
    paths = {str(row["path"]) for row in result["files"]}
    assert "scripts/system/script_base.py" not in paths
    assert not (tmp_path / "reference" / "scripts/system/script_base.py").exists()


def test_reference_tools_list_and_read_relative_text_with_pagination(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.txt").write_text("alpha-测试-omega", encoding="utf-8")
    (root / "docs" / "b.txt").write_text("bravo", encoding="utf-8")

    first = list_reference_files(root, prefix="docs", limit=1, offset=0)
    second = list_reference_files(
        root,
        prefix="docs",
        limit=1,
        offset=int(first["next_offset"]),
    )

    assert first["items"] == [
        {"path": "docs/a.txt", "bytes": len("alpha-测试-omega".encode("utf-8"))}
    ]
    assert second["items"] == [{"path": "docs/b.txt", "bytes": 5}]
    assert first["next_offset"] == 1
    assert second["next_offset"] is None
    assert str(root) not in str(first)
    assert "reference_workflow" not in first
    assert "reference_workflow" not in second

    root_listing = list_reference_files(root, limit=1)
    assert root_listing["reference_workflow"] == {
        "strategy": "progressive",
        "instruction": root_listing["reference_workflow"]["instruction"],
        "entrypoints": [],
        "implementation_escape_hatches": [],
    }
    assert root_listing["items"] == []
    assert root_listing["total"] == 2
    assert root_listing["next_offset"] is None

    page = read_reference_file(root, path="docs/a.txt", offset=6, max_chars=2)
    assert page["path"] == "docs/a.txt"
    assert page["text"] == "测试"
    assert page["next_offset"] == 8
    assert page["total_chars"] == len("alpha-测试-omega")
    assert str(root) not in str(page)


def test_reference_root_listing_routes_to_existing_authoring_entrypoints(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    scaffold = root / "scripts" / "system" / "site_script_base.py"
    public_api = root / "src" / "webarchiver" / "script_api" / "__init__.py"
    codec_runtime = root / "src" / "webarchiver" / "site_ai" / "template_tree" / "codec.py"
    for path in (scaffold, public_api, codec_runtime):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# contract\n", encoding="utf-8")

    listing = list_reference_files(root, limit=20)
    workflow = listing["reference_workflow"]
    entrypoints = {item["path"]: item for item in workflow["entrypoints"]}
    escape_hatches = {
        item["path"]: item for item in workflow["implementation_escape_hatches"]
    }

    assert workflow["strategy"] == "progressive"
    assert "Full source access remains available" in workflow["instruction"]
    assert entrypoints["scripts/system/site_script_base.py"] == {
        "role": "generated_crawler_scaffold",
        "purpose": "standard codec-backed crawler module and inherited hooks",
        "path": "scripts/system/site_script_base.py",
        "symbols": ["SiteScript"],
    }
    assert entrypoints["src/webarchiver/script_api/__init__.py"]["role"] == (
        "active_plan_public_api"
    )
    assert escape_hatches[
        "src/webarchiver/site_ai/template_tree/codec.py"
    ]["role"] == "codec_implementation"


@pytest.mark.parametrize("path", ["../secret.txt", "/tmp/secret.txt"])
def test_reference_tools_reject_escape_and_absolute_paths(
    tmp_path: Path,
    path: str,
) -> None:
    root = tmp_path / "reference"
    root.mkdir()

    with pytest.raises((ValueError, PathSafetyError)):
        read_reference_file(root, path=path)
    with pytest.raises((ValueError, PathSafetyError)):
        list_reference_files(root, prefix=path)


def test_reference_tools_reject_symlinked_paths_and_binary_content(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / "link.txt").symlink_to(outside)
    (root / "binary.bin").write_bytes(b"\xff\xfe")

    with pytest.raises(PathSafetyError, match="symlink"):
        read_reference_file(root, path="link.txt")
    with pytest.raises(PathSafetyError, match="symlink"):
        list_reference_files(root)
    with pytest.raises(ValueError, match="UTF-8"):
        read_reference_file(root, path="binary.bin")

    root_link = tmp_path / "reference-link"
    root_link.symlink_to(root, target_is_directory=True)
    with pytest.raises(PathSafetyError, match="root.*symlink"):
        list_reference_files(root_link)
