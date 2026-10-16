"""Serve one frozen experiment through the application's only resource owner.

Prepare a round with ``pixiv.run_round --prepare``, then start a single worker:
``AICHIVER_SITE_AI_ROUND_CONFIG=/absolute/round-config.json uvicorn
local_experiments.site_ai.server:create_application --factory --workers 1``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from aichiver.authoring.llm import LLMConfig
from local_experiments.site_ai.proxy_relay import temporary_http_proxy_relay
from local_experiments.site_ai.round_inputs import freeze_round_inputs


ROUND_CONFIG_ENV = "AICHIVER_SITE_AI_ROUND_CONFIG"


@contextmanager
def round_proxy_pool(configuration: Mapping[str, Any]):
    """Bind the resource owner and generator tools to the same live relay."""
    from aichiver.config import get_settings

    with temporary_http_proxy_relay(configuration["proxy_url"]) as relay:
        os.environ["AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"] = json.dumps({
            "routes": [{"name": configuration["proxy_route"], "url": relay.url}],
        })
        # API construction reads Settings before the relay exists.
        get_settings.cache_clear()
        yield


def load_configuration(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("round configuration must be a JSON object")
    return value


def _build_frozen_resources(
    configuration: Mapping[str, Any],
    build_resources: Callable[[], Any],
):
    """This factory runs inside the formal lifespan, before its coordinator."""

    resources = build_resources()
    try:
        service = resources.authoring
        config = LLMConfig(**configuration["llm"])
        service.llm_config = config
        service.build_prompt = configuration["build_prompt"]
        service.repair_prompt = configuration["repair_prompt"]
        output = Path(configuration["round_output"])
        frozen = freeze_round_inputs(
            service,
            repo_root=Path(configuration["repo_root"]),
            source_baseline=Path(configuration["source_baseline"]),
            inputs_root=Path(configuration["inputs_root"]),
            initial_data=load_configuration(Path(configuration["initial_data_path"])),
            initial_packfile_root=Path(configuration["initial_packfile_root"]),
            notes_draft_root=output / "notes",
            reuse_existing=True,
            resume_notes=bool(configuration.get("resume_notes", False)),
        )
        # Model shell imports use the exact same code as the readable snapshot.
        os.environ["PYTHONPATH"] = str(frozen.source_root / "src")
        startup = {
            "preflight": resources.authoring_preflight,
            "round_inputs": {
                "adapter": frozen.llm.adapter,
                "model": frozen.llm.model,
                "effort": frozen.llm.effort,
                "prompt_profile": frozen.prompt_profile,
                "source_root": str(frozen.source_root),
                "initial_data_root": str(frozen.initial_data_root),
                "notes_draft_root": str(frozen.notes_draft_root),
            },
        }
        output.joinpath("server-inputs.json").write_text(
            json.dumps(startup, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return resources
    except BaseException as error:
        try:
            resources.close()
        except BaseException as cleanup_error:
            error.add_note(f"experiment startup cleanup failed: {type(cleanup_error).__name__}")
        raise


def create_application():
    """Uvicorn factory; model/config hooks stay outside production code."""

    raw_path = os.environ.get(ROUND_CONFIG_ENV, "").strip()
    if not raw_path:
        raise ValueError(f"{ROUND_CONFIG_ENV} must name a prepared round configuration")
    configuration = load_configuration(Path(raw_path))
    environment = configuration["environment"]
    if not isinstance(environment, dict) or any(
        not isinstance(name, str) or not isinstance(value, str)
        for name, value in environment.items()
    ):
        raise ValueError("round environment must contain string names and values")
    os.environ.update(environment)
    codex_environment = configuration.get("codex_environment", {})
    if configuration["llm"]["adapter"] == "codex" and not codex_environment.get("CODEX_HOME"):
        raise ValueError("a Codex experiment requires its prepared anonymous CODEX_HOME")
    os.environ.update(codex_environment)
    os.environ.update(configuration.get("claude_environment", {}))

    from aichiver.config import get_settings

    get_settings.cache_clear()

    # Import after selecting the experiment's deployment paths. The regular
    # lifespan still constructs, starts, and closes the one AppResources owner.
    from aichiver.app import build_app_resources, create_serve_application

    application = create_serve_application(
        resources_factory=lambda: _build_frozen_resources(configuration, build_app_resources),
    )
    serve_lifespan = application.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        with round_proxy_pool(configuration):
            async with serve_lifespan(app):
                yield

    application.router.lifespan_context = lifespan
    return application
