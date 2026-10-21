"""Reset the development deployment, capture ordinary observations, and freeze a round."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
from sqlalchemy import create_engine, text

from aichiver.cli.http_client import OperatorHttpClient
from aichiver.db.roles import set_sqlalchemy_owner_role
from local_experiments.site_ai.llm_configuration import (
    experiment_policy, export_saved_policy, restore_and_verify,
)
from local_experiments.site_ai.pixiv.run_round import (
    DEFAULT_EXTERNAL_ROOT, DEFAULT_TURN_TIMEOUT_SECONDS, PROFILE_PATH,
    REPO_ROOT, SEED_URLS, positive_seconds,
)


def reset_package_schemas(environment: dict[str, str]) -> dict[str, object]:
    """Remove package-owned schemas omitted by the public-schema reset."""

    owner = environment.get("AICHIVER_DATABASE_OWNER_ROLE")
    database_url = environment.get("AICHIVER_DATABASE_URL")
    if not owner or not database_url:
        raise RuntimeError("source .env.local before resetting the experiment database")
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            set_sqlalchemy_owner_role(connection, owner)
            schemas = list(connection.execute(text("""
                SELECT n.nspname
                FROM pg_namespace n JOIN pg_roles r ON r.oid = n.nspowner
                WHERE r.rolname = :owner
                  AND n.nspname NOT IN ('public', 'information_schema')
                  AND n.nspname !~ '^pg_'
                  AND NOT EXISTS (
                    SELECT 1 FROM pg_extension e WHERE e.extnamespace = n.oid
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM pg_depend d
                    WHERE d.classid = 'pg_namespace'::regclass
                      AND d.objid = n.oid AND d.deptype = 'e'
                  )
                ORDER BY n.nspname
            """), {"owner": owner}).scalars())
            quote = engine.dialect.identifier_preparer.quote_identifier
            for schema in schemas:
                connection.exec_driver_sql(f"DROP SCHEMA {quote(schema)} CASCADE")
        return {"owner_role": owner, "dropped_schemas": schemas}
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--adapter", choices=("codex", "claude"), default="codex")
    parser.add_argument("--model", default="gpt-6.1-sol")
    parser.add_argument("--effort", choices=("xhigh", "max"), default="max")
    parser.add_argument(
        "--turn-timeout-seconds", type=positive_seconds,
        default=DEFAULT_TURN_TIMEOUT_SECONDS,
        help="per-CLI-turn timeout for the frozen round (default: 18000)",
    )
    parser.add_argument("--external-root", type=Path, default=DEFAULT_EXTERNAL_ROOT)
    parser.add_argument("--proxy-url", default="http://127.0.0.1:20171")
    parser.add_argument("--reset-development-data", action="store_true", required=True)
    args = parser.parse_args()
    if not args.round_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in args.round_id):
        parser.error("invalid round ID")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 8000))
    state = args.external_root.resolve() / (args.round_id + "-deployment")
    state.mkdir(parents=True, exist_ok=False)
    saved_policy = export_saved_policy(dict(os.environ))
    effective_policy = experiment_policy(
        saved_policy, adapter=args.adapter, model=args.model, effort=args.effort,
        timeout_seconds=args.turn_timeout_seconds,
    )
    deployment_names = {
        "AICHIVER_DATABASE_URL", "AICHIVER_DATABASE_OWNER_ROLE",
        "AICHIVER_OPERATOR_AUTHORIZATION", "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT",
        "AICHIVER_REPLAY_ORIGIN", "AICHIVER_PACKAGE_RENDER_ORIGIN",
    }
    environment = {
        **{name: value for name, value in os.environ.items()
           if not name.startswith("AICHIVER_") or name in deployment_names},
        "AICHIVER_APP_ORIGIN": "http://localhost:8000",
        "AICHIVER_LOCAL_ARTIFACT_ROOT": str(state / "artifacts"),
        "AICHIVER_SITE_AI_PACKAGE_STORE_ROOT": str(state / "package-store"),
        "AICHIVER_LEARNING_CHECKPOINT_DIR": str(state / "learning"),
        "AICHIVER_SITE_AI_AUTHORING_RUN_ROOT": str(state / "seed-agent-runs"),
        "AICHIVER_TOPIC_PROFILE_PATH": str(PROFILE_PATH),
        "AICHIVER_BACKGROUND_CRAWL_ENABLED": "false",
        "AICHIVER_SITE_AI_TURN_TIMEOUT_SECONDS": f"{args.turn_timeout_seconds:g}",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    log_root = REPO_ROOT / "local_experiments" / "site_ai" / "pixiv" / "preparation" / args.round_id
    log_root.mkdir(parents=True, exist_ok=False)
    (log_root / "saved-llm-policy.json").write_text(json.dumps(saved_policy, ensure_ascii=False, indent=2) + "\n")
    (log_root / "effective-llm-policy.json").write_text(json.dumps(effective_policy, ensure_ascii=False, indent=2) + "\n")
    # Discard inherited runtime overrides before constructing any Settings.
    for name in list(os.environ):
        if name.startswith("AICHIVER_"):
            os.environ.pop(name)
    os.environ.update(environment)
    reset_receipt = reset_package_schemas(environment)
    (log_root / "reset-package-schemas.json").write_text(
        json.dumps(reset_receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    with (log_root / "reset.log").open("w") as log:
        subprocess.run([sys.executable, "-m", "aichiver.main", "reset-local-schema",
                        "--i-understand-data-loss", "--bootstrap"], env=environment,
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    with (log_root / "seed-server.log").open("w") as log:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "aichiver.app:app",
                                   "--host", "127.0.0.1", "--port", "8000"],
                                  env=environment, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while True:
                if server.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("seed server failed to start; inspect seed-server.log")
                try:
                    response = httpx.get("http://127.0.0.1:8000/health", timeout=2, trust_env=False)
                    if response.status_code == 200:
                        break
                except httpx.RequestError:
                    pass
                time.sleep(0.2)
            with OperatorHttpClient.from_environment() as client:
                restored = restore_and_verify(client, saved_policy)
                (log_root / "restored-llm-api.json").write_text(json.dumps(restored, ensure_ascii=False, indent=2) + "\n")
                effective = restore_and_verify(client, effective_policy)
                (log_root / "effective-llm-api.json").write_text(json.dumps(effective, ensure_ascii=False, indent=2) + "\n")
                client.request("PATCH", "/api/site-ai/authoring-policy", payload={
                    "thresholds": "", "global_notes_auto": False,
                })
                captures = [client.request("POST", "/api/archive/captures", payload={
                    "url": url, "proxy_url": args.proxy_url, "max_seconds": 120,
                }, operation_seconds=120) for url in SEED_URLS]
            (log_root / "captures.json").write_text(json.dumps(captures, ensure_ascii=False, indent=2) + "\n")
        finally:
            server.terminate()
            server.wait(timeout=45)
    with (log_root / "prepare.log").open("w") as log:
        subprocess.run([sys.executable, "-m", "local_experiments.site_ai.pixiv.run_round",
                        "--prepare", "--round-id", args.round_id, "--adapter", args.adapter, "--model", args.model,
                        "--effort", args.effort, "--external-root", str(args.external_root),
                        "--turn-timeout-seconds", f"{args.turn_timeout_seconds:g}",
                        "--proxy-url", args.proxy_url], env=environment,
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    print(json.dumps({"status": "prepared", "round_config": str(args.external_root.resolve() / args.round_id / "round-config.json")}))


if __name__ == "__main__":
    main()
