from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.authoring.preflight.paths import _instruction_ancestry_status


def test_instruction_ancestry_probe_rejects_hidden_codex_documents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    (tmp_path / "AGENTS.md").write_text("hidden", encoding="utf-8")
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.paths.site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )

    result = _instruction_ancestry_status()

    assert result == {
        "status": "not_ready",
        "checked": True,
        "instruction_file_found": True,
    }
