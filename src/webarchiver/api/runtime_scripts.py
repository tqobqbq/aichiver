from __future__ import annotations

import difflib
import hashlib
from pathlib import Path

from webarchiver.script_runtime.helpers import (
    ScriptHelperError,
    can_enable_real_ddl,
    get_script_trial_summary,
    review_script,
)
from webarchiver.script_runtime.loader import load_script_module
from webarchiver.site_ai.script_generation import (
    generate_script_file,
    get_generated_scripts_dir,
    register_generated_script,
)


class ScriptTemplateService:
    def create_script_template(
        self,
        db,
        *,
        name: str,
        script_tables: list[str] | None,
    ) -> dict[str, object]:
        file_path = generate_script_file(
            name=name,
            script_tables=script_tables,
        )
        script = register_generated_script(db, file_path)
        return {"file_path": file_path, "script_id": script.id, "status": script.status.value}


class ScriptGovernanceService:
    def get_script_trial_summary(self, db, script_id: int) -> dict[str, object]:
        return get_script_trial_summary(db, script_id)

    def review_script(self, db, *, script_id: int, review_note: str | None, activate: bool) -> dict[str, object]:
        return review_script(db, script_id=script_id, review_note=review_note, activate=activate)

    def can_enable_real_ddl(self, db, script_id: int) -> bool:
        return can_enable_real_ddl(db, script_id)

    def load_script_module(self, script_path: str):
        return load_script_module(script_path)


class GeneratedScriptFileService:
    def list_generated_scripts(self) -> dict[str, list[str]]:
        files = sorted(path.name for path in get_generated_scripts_dir().glob("*.py"))
        return {"files": files}

    def preview_generated_script(self, script_name: str) -> dict[str, object]:
        path = _generated_path(script_name)
        if not path.exists():
            raise FileNotFoundError("generated script not found")
        source = path.read_text(encoding="utf-8")
        return {
            "script_name": script_name,
            "script_path": str(path),
            "source": source,
            "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "review_summary": {"has_source": True, "read_only": True},
        }

    def diff_generated_scripts(self, script_name: str, other_script_name: str) -> dict[str, object]:
        first = _generated_path(script_name)
        second = _generated_path(other_script_name)
        if not first.exists() or not second.exists():
            raise FileNotFoundError("one or both generated scripts not found")
        first_source = first.read_text(encoding="utf-8")
        second_source = second.read_text(encoding="utf-8")
        return {
            "script_name": script_name,
            "other_script_name": other_script_name,
            "same_source": first_source == second_source,
            "first_size": len(first_source),
            "second_size": len(second_source),
            "unified_diff": "".join(
                difflib.unified_diff(
                    first_source.splitlines(keepends=True),
                    second_source.splitlines(keepends=True),
                    fromfile=f"a/{first.name}",
                    tofile=f"b/{second.name}",
                )
            ),
        }


def _generated_path(script_name: str) -> Path:
    name = str(script_name).strip()
    if not name or Path(name).name != name or "\\" in name:
        raise FileNotFoundError("generated script not found")
    if not name.endswith(".py"):
        name += ".py"
    return get_generated_scripts_dir() / name


ScriptGovernanceError = ScriptHelperError

__all__ = [
    "GeneratedScriptFileService",
    "ScriptGovernanceError",
    "ScriptGovernanceService",
    "ScriptTemplateService",
]
