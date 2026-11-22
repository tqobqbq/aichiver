"""Every configured environment key is exactly one Settings field."""

from __future__ import annotations

from aichiver.config import ClientSettings, Settings

from tests.contract.repository_structure_support import ROOT


def _configured_keys() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return {
        line.removeprefix("# ").split("=", 1)[0]
        for line in text.splitlines()
        if "=" in line and (not line.startswith("#") or line.startswith("# AICHIVER_"))
    }


def test_env_example_documents_exactly_the_settings_fields() -> None:
    assert _configured_keys() == {f"AICHIVER_{name.upper()}" for name in Settings.model_fields}


def test_live_cli_reads_only_its_own_settings() -> None:
    assert set(ClientSettings.model_fields) == {"app_origin", "operator_authorization"}
    assert set(ClientSettings.model_fields) <= set(Settings.model_fields)
