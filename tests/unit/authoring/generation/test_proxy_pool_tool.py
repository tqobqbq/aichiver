from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "site_ai_authoring_proxy_pool.py"
POOL = json.dumps(
    {"routes": [{"name": "local-egress", "url": "http://127.0.0.1:20171"}]},
    separators=(",", ":"),
)


def _run(*arguments: str, extra_env: dict[str, str] | None = None):
    environment = dict(os.environ)
    environment["AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"] = POOL
    environment.update(extra_env or {})
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        text=True,
        capture_output=True,
        check=False,
        env=environment,
    )


def test_proxy_pool_lists_direct_and_named_routes() -> None:
    completed = _run("list")

    assert completed.returncode == 0
    assert json.loads(completed.stdout) == {
        "routes": [
            {"kind": "direct", "name": "direct"},
            {"kind": "proxy", "name": "local-egress"},
        ],
    }


def test_proxy_pool_direct_clears_ambient_proxy_and_named_route_sets_it() -> None:
    probe = (
        "import os; print(os.environ.get('HTTPS_PROXY', '<unset>'))"
    )
    direct = _run(
        "run",
        "--route",
        "direct",
        "--",
        sys.executable,
        "-c",
        probe,
        extra_env={"HTTPS_PROXY": "http://ambient.invalid"},
    )
    proxied = _run(
        "run",
        "--route",
        "local-egress",
        "--",
        sys.executable,
        "-c",
        probe,
    )

    assert direct.returncode == 0
    assert direct.stdout.strip() == "<unset>"
    assert proxied.returncode == 0
    assert proxied.stdout.strip() == "http://127.0.0.1:20171"


def test_proxy_pool_does_not_propagate_pool_descriptor_to_child() -> None:
    probe = (
        "import os; print(os.environ.get('AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON', '<unset>'))"
    )
    completed = _run(
        "run",
        "--route",
        "local-egress",
        "--",
        sys.executable,
        "-c",
        probe,
    )

    assert completed.returncode == 0
    assert completed.stdout.strip() == "<unset>"


def test_proxy_pool_rejects_malformed_url_without_traceback() -> None:
    completed = _run(
        "list",
        extra_env={
            "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON":
            '{"routes":[{"name":"bad","url":"http://["}]}',
        },
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr.strip() == "proxy-pool error: proxy pool route URL is invalid"


def test_proxy_pool_reports_missing_command_without_traceback() -> None:
    completed = _run(
        "run",
        "--route",
        "direct",
        "--",
        "/definitely/not/a-command",
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr.startswith("proxy-pool error: command could not be executed:")
    assert "Traceback" not in completed.stderr
