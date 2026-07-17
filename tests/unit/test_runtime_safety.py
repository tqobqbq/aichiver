from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
    sqlalchemy_cext_disabled_env,
)


def test_sqlalchemy_cext_disabled_env_is_an_enforced_copy() -> None:
    source = {SQLALCHEMY_CEXT_RUNTIME_ENV: "0", "KEEP": "value"}

    protected = sqlalchemy_cext_disabled_env(source)

    assert source[SQLALCHEMY_CEXT_RUNTIME_ENV] == "0"
    assert protected == {
        SQLALCHEMY_CEXT_RUNTIME_ENV: SQLALCHEMY_CEXT_RUNTIME_DISABLED,
        "KEEP": "value",
    }


@pytest.mark.parametrize(
    "module_name",
    [
        "webarchiver.site_ai.mcp_server",
        "scripts.benchmark_site_ai_codex",
    ],
)
def test_site_ai_entrypoint_disables_sqlalchemy_cext_before_import(
    module_name: str,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env.pop(SQLALCHEMY_CEXT_RUNTIME_ENV, None)
    env["PYTHONPATH"] = os.pathsep.join(
        item
        for item in (str(repo_root / "src"), str(repo_root), env.get("PYTHONPATH", ""))
        if item
    )
    code = "\n".join(
        (
            "import json, os",
            f"import {module_name}",
            "from sqlalchemy.util._has_cy import HAS_CYEXTENSION",
            (
                "print(json.dumps({'disabled': "
                f"os.environ.get({SQLALCHEMY_CEXT_RUNTIME_ENV!r}), "
                "'has_cyextension': HAS_CYEXTENSION}))"
            ),
        )
    )

    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert json.loads(result.stdout) == {
        "disabled": SQLALCHEMY_CEXT_RUNTIME_DISABLED,
        "has_cyextension": False,
    }
