from __future__ import annotations

from pathlib import Path


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCRIPTS_ROOT = DEFAULT_PROJECT_ROOT / "scripts"
DEFAULT_LOCAL_ARTIFACT_ROOT = DEFAULT_PROJECT_ROOT / ".artifacts"
