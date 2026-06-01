from __future__ import annotations

from pathlib import Path

import pytest

from webarchiver.site_ai.codex_config import (
    CodexAIConfigError,
    resolve_codex_ai_config,
)


def _write_config(path: Path, text: str) -> Path:
    path.write_text(text.strip() + "\n", encoding="utf-8")
    return path


def test_resolve_codex_ai_config_reads_active_responses_provider(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        env_key = "CODEX_LOCAL_API_KEY"
        """,
    )
    monkeypatch.setenv("CODEX_LOCAL_API_KEY", "secret-value")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.model == "gpt-5.5"
    assert config.provider_id == "codex_local"
    assert config.provider_name == "codex-local"
    assert config.base_url == "https://codex-compatible.example/v1"
    assert config.wire_api == "responses"
    assert config.api_key == "secret-value"
    assert config.api_key_source == "provider_env:CODEX_LOCAL_API_KEY"
    assert config.config_path == config_path


def test_resolve_codex_ai_config_can_select_provider_from_existing_codex_config(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "rate_limited"

        [model_providers.rate_limited]
        name = "rate-limited"
        base_url = "https://rate-limited.example/v1"
        wire_api = "responses"
        env_key = "RATE_LIMITED_API_KEY"

        [model_providers.available]
        name = "available-provider"
        base_url = "https://available.example/v1"
        wire_api = "responses"
        env_key = "AVAILABLE_API_KEY"
        """,
    )
    monkeypatch.setenv("WEBARCHIVER_CODEX_PROVIDER_ID", "available")
    monkeypatch.setenv("RATE_LIMITED_API_KEY", "rate-limited-secret")
    monkeypatch.setenv("AVAILABLE_API_KEY", "available-secret")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.provider_id == "available"
    assert config.provider_name == "available-provider"
    assert config.base_url == "https://available.example/v1"
    assert config.api_key == "available-secret"
    assert config.api_key_source == "provider_env:AVAILABLE_API_KEY"


def test_resolve_codex_ai_config_prefers_webarchiver_ai_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        env_key = "CODEX_LOCAL_API_KEY"
        """,
    )
    monkeypatch.setenv("WEBARCHIVER_AI_API_KEY", "preferred-secret")
    monkeypatch.setenv("CODEX_LOCAL_API_KEY", "provider-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "preferred-secret"
    assert config.api_key_source == "WEBARCHIVER_AI_API_KEY"


def test_resolve_codex_ai_config_falls_back_to_openai_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "openai-secret"
    assert config.api_key_source == "OPENAI_API_KEY"


def test_resolve_codex_ai_config_reads_provider_inline_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        api_key = "inline-secret"
        """,
    )
    monkeypatch.delenv("WEBARCHIVER_AI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "inline-secret"
    assert config.api_key_source == "provider_inline"


def test_resolve_codex_ai_config_reads_sibling_codex_auth_json(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    (tmp_path / "auth.json").write_text('{"OPENAI_API_KEY": "auth-json-secret"}\n', encoding="utf-8")
    monkeypatch.delenv("WEBARCHIVER_AI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "auth-json-secret"
    assert config.api_key_source == "codex_auth_json"


def test_resolve_codex_ai_config_prefers_codex_auth_json_over_global_openai_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    (tmp_path / "auth.json").write_text('{"OPENAI_API_KEY": "codex-auth-secret"}\n', encoding="utf-8")
    monkeypatch.delenv("WEBARCHIVER_AI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "global-openai-secret")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "codex-auth-secret"
    assert config.api_key_source == "codex_auth_json"


def test_resolve_codex_ai_config_uses_env_config_path(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "env-config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    monkeypatch.setenv("WEBARCHIVER_CODEX_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    config = resolve_codex_ai_config()

    assert config.config_path == config_path


def test_resolve_codex_ai_config_rejects_missing_config(tmp_path) -> None:
    missing = tmp_path / "missing.toml"

    with pytest.raises(CodexAIConfigError, match="Codex config file not found"):
        resolve_codex_ai_config(config_path=missing)


def test_resolve_codex_ai_config_rejects_missing_active_provider(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "missing_provider"
        """,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    with pytest.raises(CodexAIConfigError, match="active provider .* not found"):
        resolve_codex_ai_config(config_path=config_path)


def test_resolve_codex_ai_config_rejects_non_responses_provider(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "chat_provider"

        [model_providers.chat_provider]
        base_url = "https://codex-compatible.example/v1"
        wire_api = "chat"
        """,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    with pytest.raises(CodexAIConfigError, match="wire_api must be responses"):
        resolve_codex_ai_config(config_path=config_path)


def test_resolve_codex_ai_config_rejects_missing_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    monkeypatch.delenv("WEBARCHIVER_AI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(CodexAIConfigError, match="API key"):
        resolve_codex_ai_config(config_path=config_path)
