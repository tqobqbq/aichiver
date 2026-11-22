from __future__ import annotations

import pytest
from pydantic import ValidationError

from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from aichiver.config import Settings


def test_background_crawl_defaults_on_and_can_be_disabled_by_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AICHIVER_BACKGROUND_CRAWL_ENABLED", raising=False)
    assert Settings(_env_file=None).background_crawl_enabled is True

    monkeypatch.setenv("AICHIVER_BACKGROUND_CRAWL_ENABLED", "false")
    assert Settings(_env_file=None).background_crawl_enabled is False


def test_default_deployment_pair_is_luna_max(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AICHIVER_SITE_AI_LLM_ADAPTER", raising=False)
    monkeypatch.delenv("AICHIVER_SITE_AI_LLM_MODEL", raising=False)
    monkeypatch.delenv("AICHIVER_SITE_AI_LLM_EFFORT", raising=False)

    settings = Settings(_env_file=None)

    assert settings.site_ai_llm.model == "gpt-6.1-sol"
    assert settings.site_ai_llm.effort == "max"
    assert settings.site_ai_llm.adapter == "codex"


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max", "ultra"])
def test_claude_uses_explicit_configuration_and_allows_cli_model_aliases(effort):
    settings = Settings(
        _env_file=None, site_ai_llm_adapter="claude", site_ai_llm_model="my-provider-model", site_ai_llm_effort=effort,
    )
    assert settings.site_ai_llm.adapter == "claude"
    assert settings.site_ai_llm.model == "my-provider-model"
    assert settings.site_ai_llm.effort == effort


@pytest.mark.parametrize("options", [
    {}, {"site_ai_llm_model": "sonnet"}, {"site_ai_llm_effort": "high"},
])
def test_unused_claude_defaults_do_not_block_startup_but_bootstrap_rejects_them(options):
    settings = Settings(_env_file=None, site_ai_llm_adapter="claude", **{
        "site_ai_llm_model": None, "site_ai_llm_effort": None, **options,
    })
    with pytest.raises(ValueError, match="Claude"):
        settings.site_ai_llm


@pytest.mark.parametrize("adapter", ["codex", "claude"])
@pytest.mark.parametrize("model,effort", [(" ", "high"), ("model", "invalid"), ("model", "High")])
def test_bootstrap_policy_rejects_invalid_explicit_cli_defaults(adapter, model, effort):
    settings = Settings(
        _env_file=None, site_ai_llm_adapter=adapter, site_ai_llm_model=model, site_ai_llm_effort=effort,
    )
    with pytest.raises(ValidationError):
        default_execution_policy(settings.site_ai_llm)


@pytest.mark.parametrize("adapter", ["codex", "claude"])
def test_bootstrap_policy_roundtrips_ultra_and_optional_command(adapter):
    settings = Settings(
        _env_file=None, site_ai_llm_adapter=adapter, site_ai_llm_model="configured-model", site_ai_llm_effort="ultra",
    )
    config = settings.site_ai_llm
    assert config.command is None
    profile = default_execution_policy(config).profiles[0]
    assert (profile.adapter, profile.model, profile.effort) == (adapter, "configured-model", "ultra")
    assert profile.command == ("codex" if adapter == "codex" else "claude1")


def test_claude_configuration_is_available_from_environment(monkeypatch):
    monkeypatch.setenv("AICHIVER_SITE_AI_LLM_ADAPTER", "claude")
    monkeypatch.setenv("AICHIVER_SITE_AI_LLM_MODEL", "sonnet")
    monkeypatch.setenv("AICHIVER_SITE_AI_LLM_EFFORT", "high")
    config = Settings(_env_file=None).site_ai_llm
    assert (config.adapter, config.model, config.effort) == ("claude", "sonnet", "high")


def test_unknown_cli_adapter_fails_at_startup():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, site_ai_llm_adapter="missing")


@pytest.mark.parametrize(
    ("model", "effort"),
    [
        ("gpt-6-luna", "xhigh"),
        ("gpt-6-luna", "max"),
        ("gpt-6.1-sol", "xhigh"),
        ("gpt-6.1-sol", "max"),
        ("gpt-6.1-sol", "ultra"),
    ],
)
def test_only_declared_experiment_pairs_are_valid(model: str, effort: str) -> None:
    settings = Settings(
        _env_file=None,
        site_ai_llm_model=model,
        site_ai_llm_effort=effort,
    )

    assert settings.site_ai_llm_model == model
    assert settings.site_ai_llm_effort == effort


def test_capture_timeout_round_trips_at_compact_id_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        _env_file=None,
        default_request_timeout_seconds=CAPTURE_TIMEOUT_MAX_SECONDS,
    )
    assert settings.default_request_timeout_seconds == CAPTURE_TIMEOUT_MAX_SECONDS

    with pytest.raises(ValueError, match="default_request_timeout_seconds"):
        Settings(
            _env_file=None,
            default_request_timeout_seconds=CAPTURE_TIMEOUT_MAX_SECONDS + 1,
        )

    monkeypatch.setenv(
        "AICHIVER_DEFAULT_REQUEST_TIMEOUT_SECONDS",
        str(CAPTURE_TIMEOUT_MAX_SECONDS),
    )
    assert (
        Settings(_env_file=None).default_request_timeout_seconds
        == CAPTURE_TIMEOUT_MAX_SECONDS
    )


@pytest.mark.parametrize(
    "field_name",
    ("database_url",),
)
def test_database_urls_reject_malformed_values_without_leaking_input(
    field_name: str,
) -> None:
    secret_marker = "malformed-url-secret-marker"

    with pytest.raises(ValueError, match="valid SQLAlchemy URL") as raised:
        Settings(_env_file=None, **{field_name: secret_marker})

    assert secret_marker not in str(raised.value)


@pytest.mark.parametrize(
    "role",
    ("", "owner; RESET ROLE", "two roles", "9owner", "x" * 64),
)
def test_database_owner_role_is_one_safe_postgres_identifier(role: str) -> None:
    with pytest.raises(ValueError, match="database owner role"):
        Settings(_env_file=None, database_owner_role=role)


def test_artifact_packfile_limit_matches_locator_width() -> None:
    settings = Settings(
        _env_file=None,
        local_artifact_packfile_max_bytes=ARTIFACT_OFFSET_LIMIT - 1,
    )

    assert settings.local_artifact_packfile_max_bytes == ARTIFACT_OFFSET_LIMIT - 1
    with pytest.raises(ValueError, match="local_artifact_packfile_max_bytes"):
        Settings(
            _env_file=None,
            local_artifact_packfile_max_bytes=ARTIFACT_OFFSET_LIMIT,
        )


def test_browser_origins_are_canonical_before_use_in_replay_headers() -> None:
    settings = Settings(
        _env_file=None, app_origin=" HTTPS://Example.COM:443/ ",
        replay_origin="http://[2001:db8::1]:80/", package_render_origin="https://render.example:8443/",
    )
    assert settings.app_origin == "https://example.com"
    assert settings.replay_origin == "http://[2001:db8::1]"
    assert settings.package_render_origin == "https://render.example:8443"
