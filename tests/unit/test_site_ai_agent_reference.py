from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from webarchiver.site_ai.agent_reference import (
    build_agent_reference_tree,
    list_reference_files,
    read_reference_file,
    validate_agent_reference_tree,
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

    assert first["profile"] == "webarchiver-site-ai-agent-reference-v9"
    assert first["sha256"] == second["sha256"]
    assert first["files"] == second["files"]
    files = {str(row["path"]) for row in first["files"]}
    assert files == {
        "AGENT_REFERENCE.md",
        "docs/script-runtime-capabilities.md",
        "docs/script-runtime.md",
        "scripts/system/site_script_base.py",
        "src/webarchiver/script_api/__init__.py",
    }
    # Prompt aliases and the host control envelope are compatibility surfaces.
    # Exposing either would teach an autonomous model the retired protocol.
    assert "src/webarchiver/site_ai/agent_prompts.py" not in files
    assert "src/webarchiver/site_ai/agent_lease.py" not in files
    assert "src/webarchiver/site_ai/generation_guide.py" not in files
    assert not any(path.startswith("src/webarchiver/site_ai/") for path in files)
    assert not any(path.startswith("src/webarchiver/script_runtime/") for path in files)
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
    assert validate_agent_reference_tree(first["root"]) == {
        "status": "ok",
        "profile": "webarchiver-site-ai-agent-reference-v9",
        "file_count": len(files),
    }

    target = Path(str(first["root"]))
    assert (target / "AGENT_REFERENCE.md").is_file()
    assert "do not inspect parent directories" in (
        target / "AGENT_REFERENCE.md"
    ).read_text(encoding="utf-8")
    reference_readme = (target / "AGENT_REFERENCE.md").read_text(encoding="utf-8")
    assert "webarchiver-site-ai-agent-reference-v9" in reference_readme
    assert "Progressive entrypoints" in reference_readme
    assert "Implementation escape hatches" not in reference_readme
    assert "active_plan_public_api" in reference_readme
    assert "runtime_capability_policy" in reference_readme
    assert "implementation-source reads are unavailable" in reference_readme
    copied_text = "\n".join(
        (target / path).read_text(encoding="utf-8", errors="ignore")
        for path in sorted(files)
    )
    assert re.search(r"(?<![A-Za-z0-9_])mission(?![A-Za-z0-9_])", copied_text, re.IGNORECASE) is None
    assert "pixiv" not in copied_text.casefold()
    assert "マリア様がみてる" not in copied_text
    assert "beachaudio" not in copied_text.casefold()
    assert "10808" not in copied_text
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


def test_reference_tree_validation_rejects_stale_marker_and_extra_entries(
    tmp_path: Path,
) -> None:
    stale = tmp_path / "stale"
    build_agent_reference_tree(_repo_root(), stale)
    readme = stale / "AGENT_REFERENCE.md"
    readme.write_text(
        readme.read_text(encoding="utf-8").replace(
            "webarchiver-site-ai-agent-reference-v9",
            "webarchiver-site-ai-agent-reference-v8",
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="profile marker does not match"):
        validate_agent_reference_tree(stale)

    broad = tmp_path / "broad"
    build_agent_reference_tree(_repo_root(), broad)
    old_guide = broad / "src" / "webarchiver" / "site_ai" / "generation_guide.py"
    old_guide.parent.mkdir(parents=True)
    old_guide.write_text("legacy full guide", encoding="utf-8")

    with pytest.raises(ValueError, match="entries outside"):
        validate_agent_reference_tree(broad)


def test_reference_tree_rejects_symlinks_in_allowlisted_path_parents(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    outside_docs = tmp_path / "outside-docs"
    outside_docs.mkdir()
    (outside_docs / "script-runtime.md").write_text(
        "SECRET = True\n",
        encoding="utf-8",
    )
    os.symlink(outside_docs, source / "docs", target_is_directory=True)

    with pytest.raises(PathSafetyError, match="contains a symlink"):
        build_agent_reference_tree(source, tmp_path / "reference")


def test_reference_tree_skips_symlinked_allowlist_files(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    script_dir = source / "scripts" / "system"
    script_dir.mkdir(parents=True)
    secret = tmp_path / "secret.py"
    secret.write_text("SECRET = True\n", encoding="utf-8")
    os.symlink(secret, script_dir / "site_script_base.py")

    result = build_agent_reference_tree(source, tmp_path / "reference")
    paths = {str(row["path"]) for row in result["files"]}
    assert "scripts/system/site_script_base.py" not in paths
    assert not (
        tmp_path / "reference" / "scripts/system/site_script_base.py"
    ).exists()


def test_reference_tools_list_and_read_relative_text_with_pagination(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    (root / "docs").mkdir(parents=True)
    capability_path = root / "docs" / "script-runtime-capabilities.md"
    runtime_path = root / "docs" / "script-runtime.md"
    capability_path.write_text("alpha-测试-omega", encoding="utf-8")
    runtime_path.write_text("bravo", encoding="utf-8")

    first = list_reference_files(root, prefix="docs", limit=1, offset=0)
    second = list_reference_files(
        root,
        prefix="docs",
        limit=1,
        offset=int(first["next_offset"]),
    )

    assert first["items"] == [
        {
            "path": "docs/script-runtime-capabilities.md",
            "bytes": len("alpha-测试-omega".encode("utf-8")),
        }
    ]
    assert second["items"] == [{"path": "docs/script-runtime.md", "bytes": 5}]
    assert first["next_offset"] == 1
    assert second["next_offset"] is None
    assert str(root) not in str(first)
    assert "reference_workflow" not in first
    assert "reference_workflow" not in second

    root_listing = list_reference_files(root, limit=1)
    workflow = root_listing["reference_workflow"]
    assert workflow["profile"] == "webarchiver-site-ai-agent-reference-v9"
    assert workflow["strategy"] == "progressive"
    assert {item["path"] for item in workflow["entrypoints"]} == {
        "docs/script-runtime-capabilities.md",
        "docs/script-runtime.md",
    }
    assert workflow["implementation_escape_hatches"] == []
    assert root_listing["items"] == []
    assert root_listing["total"] == 2
    assert root_listing["next_offset"] is None

    page = read_reference_file(
        root,
        path="docs/script-runtime-capabilities.md",
        offset=6,
        max_chars=2,
    )
    assert page["profile"] == "webarchiver-site-ai-agent-reference-v9"
    assert page["path"] == "docs/script-runtime-capabilities.md"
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
    capability_policy = root / "docs" / "script-runtime-capabilities.md"
    for path in (scaffold, public_api, capability_policy):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# contract\n", encoding="utf-8")

    listing = list_reference_files(root, limit=20)
    workflow = listing["reference_workflow"]
    entrypoints = {item["path"]: item for item in workflow["entrypoints"]}

    assert workflow["strategy"] == "progressive"
    assert workflow["profile"] == "webarchiver-site-ai-agent-reference-v9"
    assert "implementation-source reads are unavailable" in workflow["instruction"]
    assert entrypoints["scripts/system/site_script_base.py"] == {
        "role": "generated_crawler_scaffold",
        "purpose": "standard codec-backed crawler module and inherited hooks",
        "path": "scripts/system/site_script_base.py",
        "symbols": ["SiteScript"],
    }
    assert entrypoints["src/webarchiver/script_api/__init__.py"]["role"] == (
        "active_plan_public_api"
    )
    assert entrypoints["docs/script-runtime-capabilities.md"]["role"] == (
        "runtime_capability_policy"
    )
    assert workflow["implementation_escape_hatches"] == []


def test_reference_tools_hide_files_outside_public_profile(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    public = root / "docs" / "script-runtime.md"
    private = root / "src" / "webarchiver" / "site_ai" / "generation_guide.py"
    public.parent.mkdir(parents=True)
    private.parent.mkdir(parents=True)
    public.write_text("public contract", encoding="utf-8")
    private.write_text("all guide topics", encoding="utf-8")

    root_listing = list_reference_files(root)

    assert root_listing["total"] == 1
    assert root_listing["items"] == []
    with pytest.raises(FileNotFoundError, match="prefix does not exist"):
        list_reference_files(root, prefix="src/webarchiver/site_ai")
    with pytest.raises(FileNotFoundError, match="public interface profile"):
        read_reference_file(
            root,
            path="src/webarchiver/site_ai/generation_guide.py",
        )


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
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    symlink_root = tmp_path / "symlink-reference"
    symlink_docs = symlink_root / "docs"
    symlink_docs.mkdir(parents=True)
    (symlink_docs / "script-runtime.md").symlink_to(outside)

    with pytest.raises(PathSafetyError, match="symlink"):
        read_reference_file(symlink_root, path="docs/script-runtime.md")
    with pytest.raises(PathSafetyError, match="symlink"):
        list_reference_files(symlink_root)

    binary_root = tmp_path / "binary-reference"
    binary_docs = binary_root / "docs"
    binary_docs.mkdir(parents=True)
    (binary_docs / "script-runtime.md").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="UTF-8"):
        read_reference_file(binary_root, path="docs/script-runtime.md")

    root_link = tmp_path / "reference-link"
    root_link.symlink_to(binary_root, target_is_directory=True)
    with pytest.raises(PathSafetyError, match="root.*symlink"):
        list_reference_files(root_link)
