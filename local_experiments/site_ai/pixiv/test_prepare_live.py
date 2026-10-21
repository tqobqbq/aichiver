from __future__ import annotations

from contextlib import nullcontext
import json
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.dialects.postgresql import dialect

from local_experiments.site_ai.pixiv import prepare_live


def test_package_schema_reset_uses_configured_owner_and_quotes_names(monkeypatch) -> None:
    queries = []
    commands = []
    disposed = []
    schemas = ["aichiver_control", 'package_"quoted']

    def execute(statement, parameters):
        queries.append((str(statement), parameters))
        return SimpleNamespace(scalars=lambda: iter(schemas))

    connection = SimpleNamespace(execute=execute, exec_driver_sql=commands.append)
    engine = SimpleNamespace(
        begin=lambda: nullcontext(connection), dialect=dialect(),
        dispose=lambda: disposed.append(True),
    )
    urls = []

    def create_engine(url):
        urls.append(url)
        return engine

    monkeypatch.setattr(prepare_live, "create_engine", create_engine)

    receipt = prepare_live.reset_package_schemas({
        "AICHIVER_DATABASE_URL": "postgresql+psycopg://app@localhost/test",
        "AICHIVER_DATABASE_OWNER_ROLE": "app_owner",
    })

    assert urls == ["postgresql+psycopg://app@localhost/test"]
    assert queries[0][1] == {"owner": "app_owner"}
    selection = queries[0][0]
    assert "r.rolname = :owner" in selection
    assert "('public', 'information_schema')" in selection
    assert "n.nspname !~ '^pg_'" in selection
    assert "pg_extension" in selection and "pg_depend" in selection
    assert commands == [
        'SET ROLE "app_owner"',
        'DROP SCHEMA "aichiver_control" CASCADE',
        'DROP SCHEMA "package_""quoted" CASCADE',
    ]
    assert receipt == {"owner_role": "app_owner", "dropped_schemas": schemas}
    assert disposed == [True]


def test_package_schema_reset_disposes_engine_after_failure(monkeypatch) -> None:
    disposed = []

    def fail(_):
        raise RuntimeError("cannot change owner role")

    engine = SimpleNamespace(
        begin=lambda: nullcontext(SimpleNamespace(exec_driver_sql=fail)),
        dispose=lambda: disposed.append(True),
    )
    monkeypatch.setattr(prepare_live, "create_engine", lambda url: engine)

    with pytest.raises(RuntimeError, match="cannot change owner role"):
        prepare_live.reset_package_schemas({
            "AICHIVER_DATABASE_URL": "postgresql+psycopg://app@localhost/test",
            "AICHIVER_DATABASE_OWNER_ROLE": "app_owner",
        })

    assert disposed == [True]


@pytest.mark.parametrize("timeout", [None, "14400"])
def test_prepare_freezes_turn_timeout_and_records_schema_cleanup(tmp_path, monkeypatch, timeout) -> None:
    from aichiver.authoring.execution_policy import default_execution_policy

    argv = [
        "prepare_live", "--round-id", "test-round", "--reset-development-data",
        "--external-root", str(tmp_path / "external"),
    ]
    if timeout is not None:
        argv.extend(["--turn-timeout-seconds", timeout])
    monkeypatch.setattr(prepare_live.sys, "argv", argv)
    monkeypatch.setattr(prepare_live.os, "environ", dict(prepare_live.os.environ))
    monkeypatch.setattr(prepare_live, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(prepare_live.socket, "socket", lambda: nullcontext(SimpleNamespace(bind=lambda address: None)))
    events = []
    policy = default_execution_policy().model_dump(mode="json")
    monkeypatch.setattr(prepare_live, "export_saved_policy", lambda environment: policy)
    receipt = {"owner_role": "app_owner", "dropped_schemas": ["old_package"]}

    def reset(environment):
        events.append(("schemas", environment))
        return receipt

    def run(command, **kwargs):
        events.append((command, kwargs["env"]))

    monkeypatch.setattr(prepare_live, "reset_package_schemas", reset)
    monkeypatch.setattr(prepare_live.subprocess, "run", run)
    monkeypatch.setattr(prepare_live.subprocess, "Popen", lambda *args, **kwargs: SimpleNamespace(
        poll=lambda: None, terminate=lambda: None, wait=lambda timeout: None,
    ))
    monkeypatch.setattr(prepare_live.httpx, "get", lambda *args, **kwargs: httpx.Response(200))
    current_policy = policy

    def request(method, path, **kwargs):
        nonlocal current_policy
        if path == "/api/site-ai/llm-config":
            if method == "PUT":
                current_policy = kwargs["payload"]
            return {"policy": current_policy}
        return {"ok": True}

    client = SimpleNamespace(request=request)
    monkeypatch.setattr(prepare_live.OperatorHttpClient, "from_environment", lambda: nullcontext(client))

    prepare_live.main()

    expected_timeout = timeout or "18000"
    assert events[0][0] == "schemas"
    assert "reset-local-schema" in events[1][0]
    command, environment = events[2]
    assert command[command.index("--turn-timeout-seconds") + 1] == expected_timeout
    assert environment["AICHIVER_SITE_AI_TURN_TIMEOUT_SECONDS"] == expected_timeout
    assert environment["AICHIVER_BACKGROUND_CRAWL_ENABLED"] == "false"
    assert environment["AICHIVER_LEARNING_CHECKPOINT_DIR"] == str(tmp_path / "external/test-round-deployment/learning")
    report = tmp_path / "local_experiments/site_ai/pixiv/preparation/test-round/reset-package-schemas.json"
    assert json.loads(report.read_text()) == receipt
    assert json.loads(report.with_name("saved-llm-policy.json").read_text()) == policy
    assert json.loads(report.with_name("restored-llm-api.json").read_text())["policy"] == policy
    assert current_policy["profiles"][0]["model"] == "gpt-6.1-sol"


@pytest.mark.parametrize("duration", ["0", "nan", "inf", "-1"])
def test_prepare_rejects_invalid_timeout_before_side_effects(tmp_path, monkeypatch, duration) -> None:
    external = tmp_path / "external"
    monkeypatch.setattr(prepare_live.sys, "argv", [
        "prepare_live", "--round-id", "test", "--reset-development-data",
        "--external-root", str(external), "--turn-timeout-seconds", duration,
    ])

    with pytest.raises(SystemExit) as raised:
        prepare_live.main()

    assert raised.value.code == 2
    assert not external.exists()
