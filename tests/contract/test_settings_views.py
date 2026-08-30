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

ROOT = Path(__file__).resolve().parents[2]


def test_each_runtime_plane_has_a_frozen_typed_settings_view() -> None:
    for view in (ExecutionSettings, LearningSettings, AuthoringSettings):
        assert is_dataclass(view)
        assert getattr(view, "__dataclass_params__").frozen is True
        assert fields(view)
        assert callable(getattr(view, "from_settings"))


def test_learning_settings_expose_only_checkpoint_ownership() -> None:
    assert {field.name for field in fields(LearningSettings)} == {
        "learning_checkpoint_path",
        "learning_checkpoint_every_updates",
    }
    assert {
        "frontier_model_path",
        "frontier_model_save_every_updates",
        "max_link_candidates_per_page",
    }.isdisjoint(Settings.model_fields)


def test_composition_builders_consume_narrow_settings_views() -> None:
    sources = {
        "src/aichiver/composition/api.py": "execution_settings",
        "src/aichiver/composition/execution_bootstrap.py": "execution_settings",
        "src/aichiver/composition/authoring.py": "authoring_settings",
        "src/aichiver/composition/governance.py": "authoring_settings",
        "src/aichiver/composition/coordinator.py": "learning_settings",
    }
    for relative, symbol in sources.items():
        source = (ROOT / relative).read_text(encoding="utf-8")
        assert symbol in source


def test_site_ai_leaf_modules_consume_narrow_settings_views() -> None:
    sources = {
        "src/aichiver/site_ai/runtime/context/archive.py": "execution_settings",
        "src/aichiver/site_ai/authoring/process/resources.py": "authoring_settings",
    }
    for relative, expected_helper in sources.items():
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        imported_names = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "aichiver.settings"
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


def test_env_example_covers_current_settings_without_unowned_controls() -> None:
    configured = {
        line.split("=", 1)[0]
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    expected = {f"AICHIVER_{name.upper()}" for name in Settings.model_fields}
    obsolete = {
        "AICHIVER_FRONTIER_MODEL_PATH",
        "AICHIVER_FRONTIER_MODEL_SAVE_EVERY_UPDATES",
        "AICHIVER_MAX_LINK_CANDIDATES_PER_PAGE",
        "AICHIVER_PLAN_WORKERS",
        "AICHIVER_SITE_AI_AGENT_RUN_ROOT",
        "AICHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL",
        "AICHIVER_SITE_AI_BUBBLEWRAP_PATH",
        "AICHIVER_SITE_AI_DATA_DATABASE_URL",
        "AICHIVER_SITE_AI_DELEGATED_CGROUP_ROOT",
        "AICHIVER_SITE_AI_INVOCATION_CLEANUP_SECONDS",
        "AICHIVER_SITE_AI_INVOCATION_STATE_ROOT",
        "AICHIVER_SITE_AI_PRIVILEGE_LAUNCHER_PATH",
        "AICHIVER_SITE_AI_RUNTIME_GID",
        "AICHIVER_SITE_AI_RUNTIME_UID",
        "AICHIVER_SITE_AI_VALIDATION_WALL_SECONDS",
        "AICHIVER_SITE_AI_WORKFLOW_GATE_TIMEOUT_SECONDS",
    }

    assert expected <= configured
    assert obsolete.isdisjoint(configured)

    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "src").rglob("*.py"))
    )
    unowned_process_controls = sorted(
        name for name in configured - expected if name not in source
    )
    assert unowned_process_controls == []
