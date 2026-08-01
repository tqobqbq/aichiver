from __future__ import annotations

import os

import pytest

from webarchiver.application import console_files as module
from webarchiver.application.console_files import (
    ConsoleFileService,
    FileConflictError,
    FileTargetError,
    sha256_text,
)


@pytest.fixture
def file_service(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    generated = scripts / "generated"
    packages = scripts / "site_packages"
    (scripts / "domain").mkdir(parents=True)
    generated.mkdir()
    packages.mkdir()
    monkeypatch.setattr(module, "scripts_root", lambda: scripts)
    monkeypatch.setattr(module, "generated_scripts_dir", lambda: generated)
    monkeypatch.setattr(module, "site_packages_root", lambda: packages)
    return ConsoleFileService(), scripts, generated, packages


def test_controlled_file_inventory_and_read_only_boundaries(file_service) -> None:
    service, scripts, generated, packages = file_service
    (scripts / "domain" / "example.py").write_text("VALUE = 1\n", encoding="utf-8")
    (scripts / "domain" / "__init__.py").write_text("", encoding="utf-8")
    (generated / "generated.py").write_text("VALUE = 2\n", encoding="utf-8")
    (packages / "knowledge" / "approved").mkdir(parents=True)
    (packages / "knowledge" / "approved" / "facts.md").write_text("Facts\n", encoding="utf-8")
    (packages / "knowledge" / "candidate").mkdir()
    (packages / "knowledge" / "candidate" / "draft.md").write_text("Draft\n", encoding="utf-8")
    (packages / "global_notes.md").write_text("Notes\n", encoding="utf-8")

    items = {item["target"]: item for item in service.list_files()["items"]}

    assert set(items) == {
        "domain:__init__.py",
        "domain:example.py",
        "generated:generated.py",
        "knowledge:approved/facts.md",
        "legacy:global_notes.md",
    }
    assert items["domain:example.py"]["llm_editable"] is True
    assert items["domain:__init__.py"]["editable"] is True
    assert items["domain:__init__.py"]["llm_editable"] is False
    assert items["generated:generated.py"]["editable"] is False


def test_manual_save_uses_sha256_cas_and_python_validation(file_service) -> None:
    service, scripts, _generated, _packages = file_service
    path = scripts / "domain" / "example.py"
    path.write_text("VALUE = 1\n", encoding="utf-8")
    digest = sha256_text("VALUE = 1\n")

    saved = service.save("domain:example.py", content="VALUE = 2\n", base_digest=digest)

    assert saved["sha256"] == sha256_text("VALUE = 2\n")
    assert path.read_text(encoding="utf-8") == "VALUE = 2\n"
    with pytest.raises(FileConflictError, match="changed after it was read"):
        service.save("domain:example.py", content="VALUE = 3\n", base_digest=digest)
    with pytest.raises(FileTargetError, match="Python compile failed"):
        service.save("domain:example.py", content="def broken(:\n", base_digest=saved["sha256"])
    assert path.read_text(encoding="utf-8") == "VALUE = 2\n"


def test_controlled_paths_reject_traversal_symlinks_and_read_only_writes(file_service) -> None:
    service, scripts, generated, _packages = file_service
    outside = scripts.parent / "outside.py"
    outside.write_text("VALUE = 1\n", encoding="utf-8")
    os.symlink(outside, scripts / "domain" / "linked.py")
    (generated / "readonly.py").write_text("VALUE = 1\n", encoding="utf-8")

    for target in ("domain:../outside.py", "domain:/tmp/outside.py", "domain:linked.py"):
        with pytest.raises((FileTargetError, FileNotFoundError)):
            service.read(target)
    with pytest.raises(FileTargetError, match="read-only"):
        service.save(
            "generated:readonly.py",
            content="VALUE = 2\n",
            base_digest=sha256_text("VALUE = 1\n"),
        )
