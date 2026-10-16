from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_experiments.site_ai import server


def _configuration(tmp_path: Path) -> dict:
    initial_data = tmp_path / "initial-data.json"
    initial_data.write_text('{"captures": [1]}', encoding="utf-8")
    return {
        "environment": {"AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON": '{"routes": []}'},
        "llm": {"adapter": "fake", "model": "frozen", "effort": "high"},
        "build_prompt": "Frozen authoring prompt",
        "repair_prompt": "Frozen repair prompt",
        "round_output": str(tmp_path),
        "repo_root": str(tmp_path / "repo"),
        "source_baseline": str(tmp_path / "source"),
        "inputs_root": str(tmp_path / "inputs"),
        "initial_data_path": str(initial_data),
        "initial_packfile_root": str(tmp_path / "packfiles"),
        "proxy_url": "http://upstream:8080",
        "proxy_route": "capture",
        "codex_environment": {"CODEX_HOME": str(tmp_path / "codex-home")},
    }


def test_experimental_server_freezes_before_the_single_formal_coordinator_starts(
    tmp_path: Path, monkeypatch,
) -> None:
    from aichiver.config import get_settings
    from aichiver.authoring.generation.capabilities import project_direct_authoring_capabilities
    from aichiver.packages import factory

    monkeypatch.setenv("AICHIVER_APPLICATION_DEPLOYMENT_REVISION", "frozen-test")
    get_settings.cache_clear()
    import aichiver.app as application

    events = []
    configuration = _configuration(tmp_path)
    configuration["environment"]["AICHIVER_LOCAL_ARTIFACT_ROOT"] = str(tmp_path / "artifacts")
    configuration_path = tmp_path / "round-config.json"
    configuration_path.write_text(json.dumps(configuration), encoding="utf-8")
    monkeypatch.setattr(server.os, "environ", dict(server.os.environ))
    monkeypatch.setenv(server.ROUND_CONFIG_ENV, str(configuration_path))
    monkeypatch.setenv("AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON", '{"routes": []}')
    get_settings.cache_clear()
    assert get_settings().site_ai_authoring_proxy_pool_json.get_secret_value() == '{"routes": []}'
    monkeypatch.setattr(factory.ApexBlacklist, "load", lambda session: factory.ApexBlacklist(()))
    authoring = SimpleNamespace()

    def start():
        assert authoring.frozen
        events.append("coordinator_started")

    resources = SimpleNamespace(
        authoring=authoring, authoring_preflight={"status": "ready"},
        coordinator=SimpleNamespace(start=start),
        close=lambda: events.append("resources_closed"),
    )

    def build():
        events.append("resources_built")
        assert server.os.environ["CODEX_HOME"] == str(tmp_path / "codex-home")
        routes = json.loads(server.os.environ["AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"])
        assert routes == {"routes": [{"name": "capture", "url": "http://relay:1234"}]}
        settings = get_settings()
        capabilities = project_direct_authoring_capabilities(settings, project_root=tmp_path)
        assert json.loads(capabilities.environment()["AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"]) == routes
        host = factory.build_host_resources(
            session_factory=lambda: nullcontext(None), layout=None, settings=settings,
        )
        try:
            assert host.http._resolve_proxy(None, "capture") == "http://relay:1234"
        finally:
            host.close()
        return resources

    def freeze(service, **inputs):
        events.append("inputs_frozen")
        assert service is authoring
        assert service.llm_config.model == "frozen"
        assert service.build_prompt == "Frozen authoring prompt"
        assert service.repair_prompt == "Frozen repair prompt"
        assert inputs["initial_data"] == {"captures": [1]}
        assert inputs["initial_packfile_root"] == tmp_path / "packfiles"
        assert inputs["notes_draft_root"] == tmp_path / "notes"
        assert inputs["reuse_existing"] is True
        service.frozen = True
        return SimpleNamespace(
            llm=service.llm_config, prompt_profile="test-build",
            source_root=inputs["source_baseline"],
            initial_data_root=tmp_path / "data", notes_draft_root=inputs["notes_draft_root"],
        )

    @contextmanager
    def relay(upstream):
        assert upstream == "http://upstream:8080"
        events.append("relay_started")
        try:
            yield SimpleNamespace(url="http://relay:1234")
        finally:
            events.append("relay_closed")

    monkeypatch.setattr(application, "build_app_resources", build)
    monkeypatch.setattr(server, "freeze_round_inputs", freeze)
    monkeypatch.setattr(server, "temporary_http_proxy_relay", relay)
    app = server.create_application()
    assert events == []

    async def exercise():
        async with app.router.lifespan_context(app):
            assert app.state.resources is resources
            events.append("serving")
        assert app.state.resources is None

    asyncio.run(exercise())

    assert events == [
        "relay_started", "resources_built", "inputs_frozen", "coordinator_started",
        "serving", "resources_closed", "relay_closed",
    ]
    startup = json.loads(tmp_path.joinpath("server-inputs.json").read_text())
    assert startup["round_inputs"]["model"] == "frozen"
    assert server.os.environ["PYTHONPATH"] == str(tmp_path / "source" / "src")
    get_settings.cache_clear()


def test_freezing_failure_closes_the_owner_before_startup(tmp_path: Path, monkeypatch) -> None:
    events = []
    resources = SimpleNamespace(
        authoring=SimpleNamespace(), close=lambda: events.append("closed"),
    )

    def fail(*args, **kwargs):
        raise ValueError("invalid frozen inputs")

    monkeypatch.setattr(server, "freeze_round_inputs", fail)
    with pytest.raises(ValueError, match="invalid frozen inputs"):
        server._build_frozen_resources(_configuration(tmp_path), lambda: resources)
    assert events == ["closed"]
    assert not tmp_path.joinpath("server-inputs.json").exists()
