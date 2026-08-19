from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.authoring.agents.codex import (
    home,
    native_runtime,
    permissions,
    turn,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _REAL_AUDIT_CODEX_ROLLOUT,
    _TEST_NATIVE_CODEX_HELPER,
    _TEST_PERMISSION_PROFILE,
)


@pytest.fixture(autouse=True)
def _isolate_native_codex_installation(monkeypatch, tmp_path) -> None:
    """Keep Codex transport tests independent from the host installation."""
    monkeypatch.setattr(
        native_runtime,
        "_resolve_native_codex_helper",
        lambda _codex_binary=None: _TEST_NATIVE_CODEX_HELPER,
    )
    monkeypatch.setattr(native_runtime, "_resolve_site_ai_codex_rtk_path", lambda: None)
    monkeypatch.setattr(
        permissions,
        "_new_site_ai_codex_permission_profile",
        lambda: _TEST_PERMISSION_PROFILE,
    )

    def prepare_home(path, **_kwargs):
        target = Path(path)
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        config_path = target / "config.toml"
        if not config_path.exists():
            config_path.write_text("", encoding="utf-8")
        return {
            "isolated_codex_home": True,
            "provider_selected": True,
            "provider_table_copied": True,
            "auth_copied": True,
            "model_catalog_copied": True,
            "proxy_environment_copied": True,
        }

    monkeypatch.setattr(home, "prepare_site_ai_codex_home", prepare_home)
    monkeypatch.setattr(
        permissions, "_assert_effective_site_ai_mcp_surface", lambda **_kwargs: None
    )
    monkeypatch.setattr(
        turn,
        "audit_codex_rollout",
        lambda codex_home, session_id, **kwargs: (
            audit_model_visible_value("")
            if str(session_id or "").startswith("sess-")
            else _REAL_AUDIT_CODEX_ROLLOUT(codex_home, session_id, **kwargs)
        ),
    )
    monkeypatch.setenv(
        home.SITE_AI_CODEX_HOME_ENV,
        str(tmp_path.parent / f".{tmp_path.name}-isolated-codex-home"),
    )
