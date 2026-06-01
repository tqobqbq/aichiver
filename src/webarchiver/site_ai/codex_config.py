from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_CODEX_CONFIG_PATH = Path("/root/.codex/config.toml")


class CodexAIConfigError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CodexAIConfig:
    model: str
    provider_id: str
    provider_name: str
    base_url: str
    wire_api: str
    api_key: str
    config_path: Path
    api_key_source: str = "unknown"

    def public_lineage(self) -> dict[str, str]:
        return {
            "model": self.model,
            "provider_id": self.provider_id,
            "provider_name": self.provider_name,
            "base_url": self.base_url,
            "wire_api": self.wire_api,
            "config_path": str(self.config_path),
        }


def resolve_codex_ai_config(config_path: str | Path | None = None) -> CodexAIConfig:
    resolved_path = _resolve_config_path(config_path)
    if not resolved_path.exists():
        raise CodexAIConfigError(f"Codex config file not found: {resolved_path}")

    with resolved_path.open("rb") as handle:
        data = tomllib.load(handle)

    model = _required_str(data, "model")
    provider_id = os.environ.get("WEBARCHIVER_CODEX_PROVIDER_ID", "").strip() or _required_str(data, "model_provider")
    providers = data.get("model_providers")
    if not isinstance(providers, dict):
        providers = {}

    provider = providers.get(provider_id)
    if not isinstance(provider, dict):
        raise CodexAIConfigError(f"active provider {provider_id!r} not found in model_providers")

    base_url = _required_str(provider, "base_url")
    wire_api = str(provider.get("wire_api") or "").strip()
    if wire_api != "responses":
        raise CodexAIConfigError(f"provider {provider_id!r} wire_api must be responses")

    api_key, api_key_source = _resolve_api_key(provider, config_path=resolved_path)
    if not api_key:
        raise CodexAIConfigError(
            "API key is required: set WEBARCHIVER_AI_API_KEY, provider env_key/api_key, OPENAI_API_KEY, or Codex auth.json"
        )

    return CodexAIConfig(
        model=model,
        provider_id=provider_id,
        provider_name=str(provider.get("name") or provider_id),
        base_url=base_url,
        wire_api=wire_api,
        api_key=api_key,
        config_path=resolved_path,
        api_key_source=api_key_source or "unknown",
    )


def _resolve_config_path(config_path: str | Path | None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser().resolve(strict=False)
    env_path = os.environ.get("WEBARCHIVER_CODEX_CONFIG_PATH")
    if env_path:
        return Path(env_path).expanduser().resolve(strict=False)
    return DEFAULT_CODEX_CONFIG_PATH


def _required_str(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CodexAIConfigError(f"{key} is required")
    return value.strip()


def _resolve_api_key(provider: dict[str, Any], *, config_path: Path) -> tuple[str | None, str | None]:
    explicit = os.environ.get("WEBARCHIVER_AI_API_KEY")
    if explicit:
        return explicit, "WEBARCHIVER_AI_API_KEY"

    env_key = provider.get("env_key")
    if isinstance(env_key, str) and env_key.strip():
        env_key_name = env_key.strip()
        provider_value = os.environ.get(env_key_name)
        if provider_value:
            return provider_value, f"provider_env:{env_key_name}"

    inline_key = provider.get("api_key")
    if isinstance(inline_key, str) and inline_key.strip():
        return inline_key.strip(), "provider_inline"

    codex_auth_key = _resolve_codex_auth_json_api_key(config_path.parent / "auth.json")
    if codex_auth_key:
        return codex_auth_key, "codex_auth_json"

    fallback = os.environ.get("OPENAI_API_KEY")
    if fallback:
        return fallback, "OPENAI_API_KEY"
    return None, None


def _resolve_codex_auth_json_api_key(auth_path: Path) -> str | None:
    if not auth_path.exists():
        return None
    try:
        payload = json.loads(auth_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CodexAIConfigError(f"Codex auth file is invalid JSON: {auth_path}") from exc
    if not isinstance(payload, dict):
        return None
    api_key = payload.get("OPENAI_API_KEY")
    if isinstance(api_key, str) and api_key.strip():
        return api_key.strip()
    return None
