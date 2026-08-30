"""Allowlisted Codex provider projection and credential isolation."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import tomllib
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aichiver.site_ai.authoring.agents.codex.errors as errors
from aichiver.site_ai.authoring.agents.codex.private_storage import (
    atomic_private_write,
)
from aichiver.site_ai.authoring.process.runtime import CliRuntimeConfigError

_CODEX_SHELL_VISIBLE_ENV_NAMES = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONPYCACHEPREFIX",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "BLACK_CACHE_DIR",
        "MYPY_CACHE_DIR",
        "RUFF_CACHE_DIR",
        "PIP_CACHE_DIR",
        "UV_CACHE_DIR",
        "PRE_COMMIT_HOME",
        "TMPDIR",
        "TMP",
        "TEMP",
    }
)
_SITE_AI_CODEX_CORE_ENV_NAMES = frozenset(
    {
        "COLORTERM",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "NO_COLOR",
        "PYTHONDONTWRITEBYTECODE",
        "TERM",
        "TZ",
    }
)
_SITE_AI_CODEX_TRANSPORT_ENV_NAMES = frozenset(
    {
        "ALL_PROXY",
        "CODEX_CA_CERTIFICATE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "all_proxy",
        "http_proxy",
        "https_proxy",
        "no_proxy",
    }
)
_SITE_AI_CODEX_IMPLICIT_ENV_NAMES = frozenset(
    {
        "HOME",
        "LOGNAME",
        "PATH",
        "SHELL",
        "USER",
        "LANG",
        "LC_ALL",
        "TERM",
        "TMPDIR",
        "TZ",
        "__CF_USER_TEXT_ENCODING",
    }
)
_SITE_AI_CODEX_CA_ENV_NAMES = frozenset(
    {
        "BUNDLE_SSL_CA_CERT",
        "CARGO_HTTP_CAINFO",
        "CODEX_CA_CERTIFICATE",
        "CODEX_CA_CERTIFICATES",
        "CURL_CA_BUNDLE",
        "GIT_SSL_CAINFO",
        "NODE_EXTRA_CA_CERTS",
        "NPM_CONFIG_CAFILE",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "npm_config_cafile",
    }
)
_SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES = frozenset(
    {
        "CODEX_HOME",
        "HOME",
        "PATH",
        *_CODEX_SHELL_VISIBLE_ENV_NAMES,
        *_SITE_AI_CODEX_CORE_ENV_NAMES,
        *_SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
        *_SITE_AI_CODEX_IMPLICIT_ENV_NAMES,
        *_SITE_AI_CODEX_CA_ENV_NAMES,
    }
)
_SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES_CASEFOLDED = frozenset(
    name.casefold() for name in _SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES
)

SITE_AI_CODEX_MODELS_CACHE = "models_cache.json"
SITE_AI_CODEX_MODELS_CACHE_MAX_BYTES = 4 * 1024 * 1024
SITE_AI_CODEX_PROXY_ENV = ".env"
SITE_AI_CODEX_PROXY_ENV_MAX_BYTES = 16 * 1024
SITE_AI_CODEX_PROXY_ENV_NAMES = frozenset(
    {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
)


def codex_shell_environment_exclusions(
    env: Mapping[str, str] | None = None,
    *,
    extra: Mapping[str, object] | list[str] | tuple[str, ...] | set[str] = (),
    visible: Mapping[str, object] | list[str] | tuple[str, ...] | set[str] = (),
) -> tuple[str, ...]:
    """Return environment names hidden from model-owned shell commands."""

    source = env if env is not None else os.environ
    names = {
        str(name).strip()
        for name in source
        if str(name).strip() and str(name).strip() not in _CODEX_SHELL_VISIBLE_ENV_NAMES
    }
    names.update(str(name).strip() for name in extra if str(name).strip())
    names.difference_update(
        str(name).strip() for name in visible if str(name).strip()
    )
    return tuple(sorted(names))


def site_ai_codex_allowlisted_env(
    *,
    home: str,
    codex_home: str,
    base_env: Mapping[str, str] | None = None,
    extra_env_names: tuple[str, ...] | list[str] | set[str] = (),
    explicit_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the complete environment for an isolated Codex subprocess."""

    source = os.environ if base_env is None else base_env
    provider_names = {str(name).strip() for name in extra_env_names}
    explicit_names = {str(name).strip() for name in (explicit_env or {})}
    if any(
        name.casefold() in _SITE_AI_CODEX_PROVIDER_RESERVED_ENV_NAMES_CASEFOLDED
        for name in provider_names
    ):
        raise CliRuntimeConfigError(
            "site-ai Codex provider environment reference is reserved"
        )
    if {name.casefold() for name in provider_names} & {
        name.casefold() for name in explicit_names
    }:
        raise CliRuntimeConfigError(
            "site-ai Codex provider environment reference conflicts with "
            "an explicit capability"
        )
    selected_names = {
        *_SITE_AI_CODEX_CORE_ENV_NAMES,
        *_SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
        *provider_names,
    }
    if any(not name or "\x00" in name or "=" in name for name in selected_names):
        raise CliRuntimeConfigError(
            "site-ai Codex environment allowlist contains an invalid name"
        )
    env = {
        name: str(source[name])
        for name in sorted(selected_names)
        if name in source and isinstance(source[name], str)
    }
    env["PATH"] = str(source.get("PATH") or os.defpath)
    env["HOME"] = str(home)
    env["CODEX_HOME"] = str(codex_home)
    # Model-owned Python is free to import and test source, but bytecode is
    # never useful authoring output. Pin this instead of inheriting a caller
    # value so imports cannot mutate read-only references or dirty candidate/.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if explicit_env:
        for raw_name, raw_value in explicit_env.items():
            name = str(raw_name).strip()
            value = str(raw_value)
            if not name or "\x00" in name or "=" in name or "\x00" in value:
                raise CliRuntimeConfigError(
                    "site-ai Codex explicit environment is malformed"
                )
            env[name] = value
    return env


# Codex 0.147's documented ``ModelProviderInfo`` schema is deliberately
# narrowed here to inert transport metadata.  Keep this a positive allowlist:
# a future provider field must be reviewed before it can cross from the user's
# Codex home into a run-isolated home.  Authentication remains file-backed
# (copied ``auth.json``) or environment-referenced; direct bearer values and
# executable credential helpers never cross this boundary.
SITE_AI_CODEX_PROVIDER_SCALAR_STRING_KEYS = frozenset(
    {"name", "base_url", "env_key", "wire_api"}
)
SITE_AI_CODEX_PROVIDER_STRING_MAP_KEYS = frozenset(
    {"query_params", "http_headers", "env_http_headers"}
)
SITE_AI_CODEX_PROVIDER_INTEGER_KEYS = frozenset(
    {
        "request_max_retries",
        "stream_max_retries",
        "stream_idle_timeout_ms",
        "websocket_connect_timeout_ms",
    }
)
SITE_AI_CODEX_PROVIDER_BOOLEAN_KEYS = frozenset(
    {
        "requires_openai_auth",
        "supports_websockets",
        "supports_standalone_web_search",
    }
)
SITE_AI_CODEX_PROVIDER_ALLOWED_KEYS = frozenset(
    {
        *SITE_AI_CODEX_PROVIDER_SCALAR_STRING_KEYS,
        *SITE_AI_CODEX_PROVIDER_STRING_MAP_KEYS,
        *SITE_AI_CODEX_PROVIDER_INTEGER_KEYS,
        *SITE_AI_CODEX_PROVIDER_BOOLEAN_KEYS,
    }
)
SITE_AI_CODEX_PROVIDER_FORBIDDEN_KEYS = frozenset(
    {
        "auth",
        "env_key_instructions",
        "experimental_bearer_token",
    }
)
_CODEX_PROVIDER_SENSITIVE_NAME_MARKERS = frozenset(
    {
        "auth",
        "authorization",
        "bearer",
        "cookie",
        "credential",
        "key",
        "password",
        "secret",
        "token",
    }
)
# These are the only user-level root settings copied into the anonymous home.
# Every copied key must be accepted by ``codex exec --strict-config``; all
# other source-home settings stay outside the isolated runtime.
SITE_AI_CODEX_INHERITED_ROOT_CONFIG_KEYS = frozenset({"service_tier"})
SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY = "openai_base_url"
SITE_AI_CODEX_BUILTIN_OPENAI_API_KEY_ENV = "OPENAI_API_KEY"
SITE_AI_CODEX_INHERITED_FEATURE_CONFIG_KEYS = frozenset({"enable_request_compression"})
_CODEX_CREDENTIAL_KEY_MARKERS = (
    "api_key",
    "authorization",
    "bearer",
    "credential",
    "headers",
    "http_headers",
    "password",
    "query_params",
    "secret",
    "token",
)


def _toml_literal(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise errors.CodexAgentTurnError(
                "unsupported non-finite Codex provider setting"
            )
        return repr(value)
    if isinstance(value, list):
        return "[" + ",".join(_toml_literal(item) for item in value) + "]"
    if isinstance(value, dict):
        entries: list[str] = []
        if not all(isinstance(raw_key, str) for raw_key in value):
            raise errors.CodexAgentTurnError(
                "Codex provider setting keys must be strings"
            )
        for raw_key in sorted(value):
            entries.append(
                f"{json.dumps(raw_key, ensure_ascii=False)}={_toml_literal(value[raw_key])}"
            )
        return "{" + ",".join(entries) + "}"
    raise errors.CodexAgentTurnError(
        f"unsupported Codex provider setting type: {type(value).__name__}"
    )


def _source_codex_home(path: str | os.PathLike[str] | None = None) -> Path:
    raw = (
        os.fspath(path)
        if path is not None
        else os.environ.get("CODEX_HOME", "").strip()
        or os.fspath(Path.home() / ".codex")
    )
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise errors.CodexAgentTurnError("source Codex home path must be absolute")
    return candidate.resolve(strict=False)


def _provider_name_tokens(value: str) -> frozenset[str]:
    return frozenset(
        token for token in re.split(r"[^a-z0-9]+", value.strip().casefold()) if token
    )


def _provider_setting_name_is_sensitive(value: str) -> bool:
    tokens = _provider_name_tokens(value)
    if tokens & _CODEX_PROVIDER_SENSITIVE_NAME_MARKERS:
        return True
    collapsed = "".join(tokens)
    return any(
        marker in collapsed
        for marker in (
            "apikey",
            "authorization",
            "authtoken",
            "bearer",
            "clientsecret",
            "cookie",
            "credential",
            "password",
            "secretkey",
            "subscriptionkey",
            "token",
        )
    )


def _validate_provider_plain_string(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise errors.CodexAgentTurnError(f"selected Codex provider {label} is invalid")
    return value


def _validate_provider_base_url(value: object) -> str:
    literal = _validate_provider_plain_string(value, label="base_url")
    try:
        parsed = urlsplit(literal)
    except ValueError as exc:
        raise errors.CodexAgentTurnError(
            "selected Codex provider base_url is invalid"
        ) from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise errors.CodexAgentTurnError("selected Codex provider base_url is invalid")
    return literal


def _validate_provider_string_map(
    value: object,
    *,
    label: str,
    reject_sensitive_names: bool,
) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        raise errors.CodexAgentTurnError(f"selected Codex provider {label} is invalid")
    sanitized: dict[str, str] = {}
    for raw_name, raw_value in value.items():
        name = _validate_provider_plain_string(raw_name, label=label)
        item = _validate_provider_plain_string(raw_value, label=label)
        if reject_sensitive_names and _provider_setting_name_is_sensitive(name):
            raise errors.CodexAgentTurnError(
                f"selected Codex provider {label} contains a credential-like name"
            )
        sanitized[name] = item
    return sanitized


def _sanitize_selected_codex_provider(
    provider: object,
    *,
    selected: str,
) -> dict[str, object]:
    """Return only reviewed, non-executable Codex provider transport fields."""

    if not isinstance(provider, dict):
        raise errors.CodexAgentTurnError(
            "selected Codex model provider definition must be a table"
        )
    if selected == "amazon-bedrock":
        # Profile/region alone still leave the AWS SDK credential chain free to
        # consult ambient files or instance metadata.  The isolated runtime
        # does not yet materialize a host-owned AWS credential source or force
        # IMDS off, so this provider must fail closed rather than silently
        # falling back outside the anonymous HOME.
        raise errors.CodexAgentTurnError(
            "selected Codex amazon-bedrock provider is unavailable in the isolated runtime"
        )
    keys = set(provider)
    if not all(isinstance(key, str) for key in keys):
        raise errors.CodexAgentTurnError("selected Codex provider keys must be strings")
    if "auth" in keys:
        raise errors.CodexAgentTurnError(
            "selected Codex provider command-backed auth is forbidden"
        )
    if "experimental_bearer_token" in keys:
        raise errors.CodexAgentTurnError(
            "selected Codex provider direct bearer token is forbidden"
        )
    forbidden = keys & SITE_AI_CODEX_PROVIDER_FORBIDDEN_KEYS
    if forbidden:
        # Keep the error independent from local provider field names. Some
        # future name could itself disclose deployment or credential details.
        raise errors.CodexAgentTurnError(
            "selected Codex provider contains a forbidden setting"
        )
    if keys - SITE_AI_CODEX_PROVIDER_ALLOWED_KEYS:
        raise errors.CodexAgentTurnError(
            "selected Codex provider contains an unsupported setting"
        )

    sanitized: dict[str, object] = {}
    for key in SITE_AI_CODEX_PROVIDER_SCALAR_STRING_KEYS:
        if key not in provider:
            continue
        value = provider[key]
        if key == "base_url":
            sanitized[key] = _validate_provider_base_url(value)
        else:
            literal = _validate_provider_plain_string(value, label=key)
            if key == "wire_api" and literal != "responses":
                raise errors.CodexAgentTurnError(
                    "selected Codex provider wire_api is invalid"
                )
            sanitized[key] = literal
    for key in SITE_AI_CODEX_PROVIDER_STRING_MAP_KEYS:
        if key not in provider:
            continue
        sanitized[key] = _validate_provider_string_map(
            provider[key],
            label=key,
            # Direct credentials belong in env_key/env_http_headers or the
            # private auth copy, never in a static config map.
            reject_sensitive_names=key != "env_http_headers",
        )
    for key in SITE_AI_CODEX_PROVIDER_INTEGER_KEYS:
        if key not in provider:
            continue
        value = provider[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise errors.CodexAgentTurnError(
                f"selected Codex provider {key} is invalid"
            )
        sanitized[key] = value
    for key in SITE_AI_CODEX_PROVIDER_BOOLEAN_KEYS:
        if key not in provider:
            continue
        value = provider[key]
        if not isinstance(value, bool):
            raise errors.CodexAgentTurnError(
                f"selected Codex provider {key} is invalid"
            )
        sanitized[key] = value

    auth_modes = sum(
        (
            bool(sanitized.get("env_key")),
            sanitized.get("requires_openai_auth") is True,
        )
    )
    if auth_modes > 1:
        raise errors.CodexAgentTurnError(
            "selected Codex provider authentication settings conflict"
        )

    return sanitized


def _read_source_provider_config(source_home: Path) -> dict[str, object]:
    """Read the selected provider and non-executable transport preferences."""
    config_path = source_home / "config.toml"
    if not config_path.exists():
        return {}
    if config_path.is_symlink():
        raise errors.CodexAgentTurnError("source Codex config must be a regular file")
    try:
        info = config_path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise errors.CodexAgentTurnError(
                "source Codex config must be a regular file"
            )
        with config_path.open("rb") as handle:
            source = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise errors.CodexAgentTurnError(
            "source Codex provider config is unreadable"
        ) from exc
    sanitized: dict[str, object] = {}
    selected = source.get("model_provider")
    selected_provider_table = False
    if selected is not None:
        if not isinstance(selected, str) or not selected.strip():
            raise errors.CodexAgentTurnError(
                "source Codex model_provider must be a non-empty string"
            )
        selected = selected.strip()
        sanitized["model_provider"] = selected
        providers = source.get("model_providers")
        if providers is not None:
            if not isinstance(providers, dict):
                raise errors.CodexAgentTurnError(
                    "source Codex model_providers must be a table"
                )
            provider = providers.get(selected)
            if provider is not None:
                selected_provider_table = True
                sanitized["model_providers"] = {
                    selected: _sanitize_selected_codex_provider(
                        provider,
                        selected=selected,
                    )
                }
        if selected == "amazon-bedrock" and "model_providers" not in sanitized:
            raise errors.CodexAgentTurnError(
                "selected Codex amazon-bedrock provider is unavailable in the isolated runtime"
            )
    if SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY in source:
        # ``openai_base_url`` is the documented transport override for the
        # built-in ``openai`` provider.  It is unrelated to a selected custom
        # provider (including an explicitly declared provider table named
        # ``openai``), so only project it for the actual built-in selection.
        builtin_openai_selected = (
            selected is None or selected == "openai"
        ) and not selected_provider_table
        if builtin_openai_selected:
            sanitized[SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY] = (
                _validate_provider_base_url(
                    source[SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY]
                )
            )
    for key in SITE_AI_CODEX_INHERITED_ROOT_CONFIG_KEYS:
        if key not in source:
            continue
        value = source[key]
        if not isinstance(value, str) or not value.strip():
            raise errors.CodexAgentTurnError(
                "source Codex service_tier must be a non-empty string"
            )
        sanitized[key] = value.strip()
    source_features = source.get("features")
    if source_features is not None:
        if not isinstance(source_features, dict):
            raise errors.CodexAgentTurnError("source Codex features must be a table")
        inherited_features: dict[str, bool] = {}
        for key in SITE_AI_CODEX_INHERITED_FEATURE_CONFIG_KEYS:
            if key not in source_features:
                continue
            value = source_features[key]
            if not isinstance(value, bool):
                raise errors.CodexAgentTurnError(
                    f"source Codex features.{key} must be a boolean"
                )
            inherited_features[key] = value
        if inherited_features:
            sanitized["features"] = inherited_features
    return sanitized


def _encode_isolated_provider_config(payload: dict[str, object]) -> str:
    lines: list[str] = []
    for key in sorted(payload):
        lines.append(f"{key} = {_toml_literal(payload[key])}")
    encoded = "\n".join(lines) + ("\n" if lines else "")
    try:
        decoded = tomllib.loads(encoded)
    except tomllib.TOMLDecodeError as exc:
        raise errors.CodexAgentTurnError(
            "failed to encode isolated Codex provider config"
        ) from exc
    if decoded != payload:
        raise errors.CodexAgentTurnError(
            "isolated Codex provider config did not round-trip"
        )
    return encoded


def _validate_isolated_provider_config(config_path: Path) -> dict[str, object]:
    if config_path.is_symlink():
        raise errors.CodexAgentTurnError("isolated Codex config must be a regular file")
    try:
        info = config_path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise errors.CodexAgentTurnError(
                "isolated Codex config must be a regular file"
            )
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise errors.CodexAgentTurnError(
            "isolated Codex provider config is unreadable"
        ) from exc
    allowed = {
        "features",
        "model_provider",
        "model_providers",
        SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY,
        *SITE_AI_CODEX_INHERITED_ROOT_CONFIG_KEYS,
    }
    if set(payload) - allowed:
        raise errors.CodexAgentTurnError(
            "isolated Codex config contains unsafe settings"
        )
    service_tier = payload.get("service_tier")
    if service_tier is not None and (
        not isinstance(service_tier, str) or not service_tier
    ):
        raise errors.CodexAgentTurnError("isolated Codex service_tier is invalid")
    features = payload.get("features")
    if features is not None:
        if not isinstance(features, dict) or set(features) - set(
            SITE_AI_CODEX_INHERITED_FEATURE_CONFIG_KEYS
        ):
            raise errors.CodexAgentTurnError("isolated Codex feature config is invalid")
        if any(not isinstance(value, bool) for value in features.values()):
            raise errors.CodexAgentTurnError("isolated Codex feature config is invalid")
    selected = payload.get("model_provider")
    providers = payload.get("model_providers")
    openai_base_url = payload.get(SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY)
    if openai_base_url is not None:
        if _validate_provider_base_url(openai_base_url) != openai_base_url:
            raise errors.CodexAgentTurnError(
                "isolated Codex openai_base_url is invalid"
            )
        if selected not in {None, "openai"} or providers is not None:
            raise errors.CodexAgentTurnError(
                "isolated Codex openai_base_url has no built-in openai selection"
            )
    if selected is None:
        if providers is not None:
            raise errors.CodexAgentTurnError(
                "isolated Codex provider table has no selection"
            )
        return payload
    if not isinstance(selected, str) or not selected:
        raise errors.CodexAgentTurnError("isolated Codex model_provider is invalid")
    if selected == "amazon-bedrock":
        raise errors.CodexAgentTurnError(
            "selected Codex amazon-bedrock provider is unavailable in the isolated runtime"
        )
    if providers is not None:
        if not isinstance(providers, dict) or set(providers) != {selected}:
            raise errors.CodexAgentTurnError(
                "isolated Codex config must contain only the selected provider"
            )
        if not isinstance(providers[selected], dict):
            raise errors.CodexAgentTurnError(
                "isolated Codex provider definition is invalid"
            )
        normalized = _sanitize_selected_codex_provider(
            providers[selected],
            selected=selected,
        )
        if normalized != providers[selected]:
            raise errors.CodexAgentTurnError(
                "isolated Codex provider definition is invalid"
            )
    return payload


def _selected_codex_provider_env_names(codex_home: Path) -> tuple[str, ...]:
    """Return only environment references declared by the selected provider."""

    payload = _validate_isolated_provider_config(codex_home / "config.toml")
    selected = payload.get("model_provider")
    providers = payload.get("model_providers")
    provider = (
        providers.get(selected)
        if isinstance(selected, str) and isinstance(providers, dict)
        else None
    )
    references: set[str] = set()
    if isinstance(provider, dict):
        env_key = provider.get("env_key")
        if env_key is not None:
            if not isinstance(env_key, str):
                raise errors.CodexAgentTurnError(
                    "selected Codex provider env_key is invalid"
                )
            references.add(env_key)
        env_http_headers = provider.get("env_http_headers")
        if env_http_headers is not None:
            if not isinstance(env_http_headers, Mapping):
                raise errors.CodexAgentTurnError(
                    "selected Codex provider env_http_headers is invalid"
                )
            if any(not isinstance(value, str) for value in env_http_headers.values()):
                raise errors.CodexAgentTurnError(
                    "selected Codex provider env_http_headers is invalid"
                )
            references.update(env_http_headers.values())
    elif selected in {None, "openai"}:
        # File-backed ChatGPT/API authentication remains preferred when the
        # isolated home contains the copied regular auth file.  Otherwise the
        # built-in provider's documented environment credential is the one
        # selected authentication reference; custom providers never inherit it.
        auth_path = codex_home / "auth.json"
        if not auth_path.exists():
            references.add(SITE_AI_CODEX_BUILTIN_OPENAI_API_KEY_ENV)
    if any(
        not name or name != name.strip() or "\x00" in name or "=" in name
        for name in references
    ):
        raise errors.CodexAgentTurnError(
            "selected Codex provider environment reference is invalid"
        )
    return tuple(sorted(references))


def build_site_ai_codex_subprocess_env(
    *,
    codex_home: str | os.PathLike[str],
    home: str | os.PathLike[str],
    base_env: Mapping[str, str] | None = None,
    authoring_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the production Codex environment with direct app capabilities."""

    resolved_codex_home = Path(codex_home).expanduser().resolve(strict=False)
    resolved_home = Path(home).expanduser().resolve(strict=False)
    explicit_authoring: dict[str, str] = {}
    if authoring_env is not None:
        for raw_name, raw_value in authoring_env.items():
            name = str(raw_name).strip()
            value = str(raw_value)
            if (
                not name
                or name in {"CODEX_HOME", "HOME", "PATH"}
                or "\x00" in name
                or "=" in name
                or not value
                or "\x00" in value
            ):
                raise errors.CodexAgentTurnError(
                    "site-AI direct authoring environment is invalid"
                )
            explicit_authoring[name] = value
    try:
        return site_ai_codex_allowlisted_env(
            home=str(resolved_home),
            codex_home=str(resolved_codex_home),
            base_env=base_env,
            extra_env_names=_selected_codex_provider_env_names(resolved_codex_home),
            explicit_env=explicit_authoring,
        )
    except CliRuntimeConfigError as exc:
        raise errors.CodexAgentTurnError(
            "site-AI Codex subprocess environment is invalid"
        ) from exc


def _isolated_codex_credential_values(
    codex_home: Path,
    *,
    environment: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Read credential leaves for host-only model-boundary matching.

    Values returned here must never enter prompts, argv, exceptions, or metrics.
    The caller uses them only as exact forbidden literals and the public audit
    reports value-free category counts.
    """

    def collect(
        value: object,
        *,
        sensitive_parent: bool = False,
        skip_environment_references: bool = False,
    ) -> set[str]:
        found: set[str] = set()
        if isinstance(value, dict):
            for raw_key, child in value.items():
                normalized_key = re.sub(
                    r"[^a-z0-9]+",
                    "_",
                    str(raw_key).strip().casefold(),
                ).strip("_")
                if skip_environment_references and normalized_key in {
                    "env_http_headers",
                    "env_key",
                }:
                    # These leaves name host environment variables; they are
                    # not credentials themselves. Resolve only the selected
                    # provider's references below without returning the names.
                    continue
                sensitive = sensitive_parent or any(
                    marker in normalized_key for marker in _CODEX_CREDENTIAL_KEY_MARKERS
                )
                found.update(
                    collect(
                        child,
                        sensitive_parent=sensitive,
                        skip_environment_references=skip_environment_references,
                    )
                )
            return found
        if isinstance(value, list):
            for child in value:
                found.update(
                    collect(
                        child,
                        sensitive_parent=sensitive_parent,
                        skip_environment_references=skip_environment_references,
                    )
                )
            return found
        if isinstance(value, str):
            literal = value.strip()
            if sensitive_parent and literal:
                found.add(literal)
                return found
            try:
                parsed = urlsplit(literal)
            except ValueError:
                return found
            if parsed.scheme and parsed.netloc and "@" in parsed.netloc:
                # Match the complete credential-bearing URL without exposing
                # any of its components through metrics or diagnostics.
                found.add(literal)
        return found

    values: set[str] = set()
    config_path = codex_home / "config.toml"
    if os.path.lexists(config_path):
        config_payload = _validate_isolated_provider_config(config_path)
        values.update(
            collect(
                config_payload,
                skip_environment_references=True,
            )
        )
        if environment is not None:
            selected = config_payload.get("model_provider")
            providers = config_payload.get("model_providers")
            selected_provider = (
                providers.get(selected)
                if isinstance(selected, str) and isinstance(providers, dict)
                else None
            )
            if isinstance(selected_provider, dict):
                references: set[str] = set()
                env_key = selected_provider.get("env_key")
                if isinstance(env_key, str) and env_key:
                    references.add(env_key)
                env_http_headers = selected_provider.get("env_http_headers")
                if isinstance(env_http_headers, Mapping):
                    references.update(
                        name
                        for name in env_http_headers.values()
                        if isinstance(name, str) and name
                    )
                for name in references:
                    environment_value = environment.get(name)
                    if isinstance(environment_value, str):
                        literal = environment_value.strip()
                        if literal:
                            values.add(literal)

    auth_path = codex_home / "auth.json"
    if os.path.lexists(auth_path):
        if auth_path.is_symlink():
            raise errors.CodexAgentTurnError(
                "isolated Codex credential inventory is unavailable"
            )
        try:
            info = auth_path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise errors.CodexAgentTurnError(
                    "isolated Codex credential inventory is unavailable"
                )
            auth_payload = json.loads(auth_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise errors.CodexAgentTurnError(
                "isolated Codex credential inventory is unavailable"
            ) from exc
        values.update(collect(auth_payload))
    return tuple(sorted(values))


def _redact_codex_provider_credentials(value: object) -> object:
    """Preserve provider schema while replacing preflight credential leaves."""

    def redact_url_userinfo(literal: str) -> str:
        try:
            parsed = urlsplit(literal)
        except ValueError:
            return literal
        if not parsed.scheme or not parsed.netloc or "@" not in parsed.netloc:
            return literal
        authority = parsed.netloc.rsplit("@", 1)[1]
        if not authority:
            return "site-ai-preflight-redacted"
        return urlunsplit(
            (parsed.scheme, authority, parsed.path, parsed.query, parsed.fragment)
        )

    def redact(item: object, *, sensitive_parent: bool = False) -> object:
        if isinstance(item, dict):
            sanitized: dict[str, object] = {}
            for raw_key, child in item.items():
                key = str(raw_key)
                normalized_key = re.sub(
                    r"[^a-z0-9]+",
                    "_",
                    key.strip().casefold(),
                ).strip("_")
                if normalized_key.endswith("base_url") and isinstance(child, str):
                    sanitized[key] = "http://127.0.0.1:0/site-ai-preflight-redacted"
                    continue
                sensitive = sensitive_parent or any(
                    marker in normalized_key for marker in _CODEX_CREDENTIAL_KEY_MARKERS
                )
                sanitized[key] = redact(child, sensitive_parent=sensitive)
            return sanitized
        if isinstance(item, list):
            return [redact(child, sensitive_parent=sensitive_parent) for child in item]
        if sensitive_parent and isinstance(item, str):
            return "site-ai-preflight-redacted"
        if isinstance(item, str):
            return redact_url_userinfo(item)
        return item

    return redact(value)


def _copy_source_proxy_environment(source_home: Path, target: Path) -> bool:
    """Copy only the local Codex proxy routing variables from ``.env``."""

    source = source_home / SITE_AI_CODEX_PROXY_ENV
    if not source.exists():
        return False
    if source.is_symlink():
        raise errors.CodexAgentTurnError(
            "source Codex proxy environment must be a regular file"
        )
    try:
        info = source.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size <= 0
            or info.st_size > SITE_AI_CODEX_PROXY_ENV_MAX_BYTES
        ):
            raise errors.CodexAgentTurnError(
                "source Codex proxy environment must be a bounded regular file"
            )
        payload = source.read_bytes()
        text = payload.decode("utf-8")
    except errors.CodexAgentTurnError:
        raise
    except (OSError, UnicodeError) as exc:
        raise errors.CodexAgentTurnError(
            "source Codex proxy environment is unreadable"
        ) from exc
    observed: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        name, separator, value = stripped.partition("=")
        name = name.strip()
        value = value.strip()
        if (
            not separator
            or name not in SITE_AI_CODEX_PROXY_ENV_NAMES
            or name in observed
            or not value
            or any(
                ord(character) < 0x20 or ord(character) == 0x7F for character in value
            )
        ):
            raise errors.CodexAgentTurnError(
                "source Codex proxy environment is malformed"
            )
        if name != "NO_PROXY":
            try:
                parsed = urlsplit(value.strip("\"'"))
                port = parsed.port
            except ValueError as exc:
                raise errors.CodexAgentTurnError(
                    "source Codex proxy environment is malformed"
                ) from exc
            if (
                parsed.scheme not in {"http", "https", "socks5", "socks5h"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or port is None
                or not 1 <= port <= 65535
            ):
                raise errors.CodexAgentTurnError(
                    "source Codex proxy environment is malformed"
                )
        observed.add(name)
    if not observed:
        raise errors.CodexAgentTurnError("source Codex proxy environment is malformed")
    atomic_private_write(target, payload)
    return True


def _copy_source_models_cache(source_home: Path, target: Path) -> bool:
    """Copy the current provider model catalog without user history or memory."""

    source = source_home / SITE_AI_CODEX_MODELS_CACHE
    if not source.exists():
        return False
    if source.is_symlink():
        raise errors.CodexAgentTurnError(
            "source Codex model catalog must be a regular file"
        )
    try:
        info = source.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size <= 0
            or info.st_size > SITE_AI_CODEX_MODELS_CACHE_MAX_BYTES
        ):
            raise errors.CodexAgentTurnError(
                "source Codex model catalog must be a bounded regular file"
            )
        payload = source.read_bytes()
        decoded = json.loads(payload)
    except errors.CodexAgentTurnError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise errors.CodexAgentTurnError(
            "source Codex model catalog is unreadable"
        ) from exc
    models = decoded.get("models") if isinstance(decoded, dict) else None
    if (
        not isinstance(models, list)
        or not models
        or any(
            not isinstance(model, dict)
            or not isinstance(model.get("slug"), str)
            or not str(model["slug"]).strip()
            for model in models
        )
    ):
        raise errors.CodexAgentTurnError("source Codex model catalog is malformed")
    atomic_private_write(target, payload)
    return True


def _copy_source_auth(source_home: Path, target: Path) -> bool:
    source = source_home / "auth.json"
    if not source.exists():
        return False
    if source.is_symlink():
        raise errors.CodexAgentTurnError("source Codex auth must be a regular file")
    try:
        info = source.stat()
        if not stat.S_ISREG(info.st_mode):
            raise errors.CodexAgentTurnError("source Codex auth must be a regular file")
        payload = source.read_bytes()
    except OSError as exc:
        raise errors.CodexAgentTurnError("source Codex auth is unreadable") from exc
    atomic_private_write(target, payload)
    return True
