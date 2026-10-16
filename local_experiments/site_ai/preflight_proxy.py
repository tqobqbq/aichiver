"""Check a prepared round's real proxy tool and runtime without an app owner."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from aichiver.authoring.generation.capabilities import project_direct_authoring_capabilities
from aichiver.config import get_settings
from aichiver.packages.factory import build_host_resources
from local_experiments.site_ai.server import load_configuration, round_proxy_pool


def preflight(configuration: dict, *, url: str) -> dict:
    os.environ.update(configuration["environment"])
    get_settings.cache_clear()
    # Reproduce API construction's early cache fill before the relay exists.
    get_settings()
    source = Path(configuration["inputs_root"]) / "source"
    if not source.is_dir():
        source = Path(configuration["source_baseline"])
    with round_proxy_pool(configuration):
        settings = get_settings()
        capabilities = project_direct_authoring_capabilities(settings, project_root=source)
        environment = {**os.environ, **capabilities.environment()}
        listed = subprocess.run(
            [sys.executable, str(capabilities.proxy_tool_path), "list"],
            env=environment, check=True, capture_output=True, text=True,
        )
        routes = json.loads(listed.stdout)["routes"]
        name = configuration["proxy_route"]
        assert {"name": name, "kind": "proxy"} in routes
        probe = subprocess.run(
            [
                sys.executable, str(capabilities.proxy_tool_path), "run", "--route", name,
                "--", "curl", "--max-time", "30", "--silent", "--show-error",
                "--output", "/dev/null", "--write-out", "%{http_code}", url,
            ],
            env=environment, check=True, capture_output=True, text=True,
        )
        # Read the existing blacklist only. No migration, leader, worker, queue,
        # package execution, artifact write, or LLM invocation is started.
        engine = create_engine(settings.database_url)
        try:
            host = build_host_resources(
                engine=engine, session_factory=sessionmaker(engine), layout=None,
                settings=settings, reserve_request=None,
            )
            try:
                configured_route = json.loads(capabilities.proxy_pool_json)["routes"][0]
                assert host.http._resolve_proxy(None, name) == configured_route["url"]
                response = host.http.get(url, proxy_route=name)
            finally:
                host.close()
        finally:
            engine.dispose()
        report = {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "url": url,
            "routes": routes,
            "tool_status_code": int(probe.stdout),
            "runtime_status_code": response.status_code,
            "runtime_body_bytes": len(response.body),
            "runtime_body_sha256": hashlib.sha256(response.body).hexdigest(),
            "same_route_binding": True,
            "llm_invoked": False,
            "application_owner_started": False,
        }
        report["status"] = (
            "passed" if report["tool_status_code"] == response.status_code == 200 else "failed"
        )
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-config", type=Path, required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    report = preflight(load_configuration(arguments.round_config), url=arguments.url)
    encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if arguments.output is not None:
        arguments.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
