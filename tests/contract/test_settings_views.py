from __future__ import annotations

import ast
from dataclasses import fields, is_dataclass
from pathlib import Path

from aichiver.settings import (
    AuthoringSettings,
    ExecutionSettings,
    LearningSettings,
    Settings,
)


def test_each_runtime_plane_has_a_frozen_typed_settings_view() -> None:
    for view in (ExecutionSettings, LearningSettings, AuthoringSettings):
        assert is_dataclass(view)
        assert getattr(view, "__dataclass_params__").frozen is True
        assert fields(view)
        assert callable(getattr(view, "from_settings"))


def test_composition_builders_consume_narrow_settings_views() -> None:
    root = Path(__file__).resolve().parents[2]
    sources = {
        "src/aichiver/composition/api.py": "execution_settings",
        "src/aichiver/composition/execution_bootstrap.py": "execution_settings",
        "src/aichiver/composition/authoring.py": "authoring_settings",
        "src/aichiver/composition/governance.py": "authoring_settings",
        "src/aichiver/learning/model/ftrl.py": "learning_settings",
    }
    for relative, symbol in sources.items():
        source = (root / relative).read_text(encoding="utf-8")
        assert symbol in source


def test_site_ai_leaf_modules_consume_narrow_settings_views() -> None:
    root = Path(__file__).resolve().parents[2]
    sources = {
        "src/aichiver/site_ai/runtime/context/archive.py": "execution_settings",
        "src/aichiver/site_ai/authoring/tools/live_routes.py": "authoring_settings",
    }
    for relative, expected_helper in sources.items():
        tree = ast.parse((root / relative).read_text(encoding="utf-8"))
        imported_names = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            and node.module == "aichiver.settings"
            for alias in node.names
        }
        called_names = {
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        attribute_names = {
            node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
        }

        assert expected_helper in imported_names
        assert expected_helper in called_names
        assert {"Settings", "get_settings"}.isdisjoint(
            imported_names | called_names | attribute_names
        )


def test_authoring_settings_include_live_fetch_proxy_policy() -> None:
    projected = AuthoringSettings.from_settings(
        Settings(
            _env_file=None,
            proxy_pool_enabled=True,
            proxy_cooldown_seconds=17.5,
        )
    )

    assert projected.proxy_pool_enabled is True
    assert projected.proxy_cooldown_seconds == 17.5
