from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import ParseResult, urlparse

_SENSITIVE_KEY_MARKERS = ("api_key", "secret", "token", "password")


def _notification_webhook_readiness_profile(
    *,
    profile: str,
    command: str,
    limitation: str,
    supported_sender_commands: list[str] | None = None,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    timeout_seconds: int,
    require_webhook_url: bool,
) -> dict[str, object]:
    blockers: list[str] = []
    warnings: list[str] = []
    resolved_webhook_url: str | None = None
    webhook_url_source: str | None = None
    webhook_scheme: str | None = None

    if not isinstance(allow_insecure_http, bool):
        blockers.append("allow_insecure_http_must_be_boolean")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        blockers.append("timeout_seconds_out_of_range")

    sources = [
        source
        for source, value in (
            ("argument", webhook_url),
            ("environment", webhook_url_env),
            ("file", webhook_url_file),
        )
        if isinstance(value, str) and value.strip()
    ]
    if len(sources) > 1:
        blockers.append("multiple_webhook_url_sources")
    elif not sources:
        if require_webhook_url:
            blockers.append("webhook_url_source_missing")
    else:
        webhook_url_source = sources[0]
        value: str | None = None
        if webhook_url_source == "argument":
            value = webhook_url.strip() if isinstance(webhook_url, str) else None
        elif webhook_url_source == "environment":
            try:
                env_name = _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
            except ValueError:
                blockers.append("webhook_url_env_invalid")
            else:
                env_value = os.environ.get(env_name)
                if isinstance(env_value, str) and env_value.strip():
                    value = env_value.strip()
                else:
                    blockers.append("webhook_url_env_unset_or_empty")
        else:
            try:
                file_path = _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=2048)
            except ValueError:
                blockers.append("webhook_url_file_invalid")
            else:
                try:
                    value = Path(file_path).read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError):
                    blockers.append("webhook_url_file_unreadable")
                if value == "":
                    blockers.append("webhook_url_file_empty")
        if value:
            try:
                resolved_webhook_url, parsed_url = _validated_cli_webhook_url(
                    value,
                    allow_insecure_http=allow_insecure_http,
                )
                webhook_scheme = parsed_url.scheme
            except ValueError as exc:
                message = str(exc)
                if "use https" in message:
                    blockers.append("webhook_url_insecure_http_blocked")
                elif "absolute https URL" in message:
                    blockers.append("webhook_url_not_absolute_http_url")
                else:
                    blockers.append("webhook_url_invalid")

    if allow_insecure_http:
        warnings.append("insecure_http_allowed_for_local_testing")
    readiness_status = "ready" if not blockers else "blocked"
    return {
        "profile": profile,
        "readiness_status": readiness_status,
        "webhook_url_source": webhook_url_source,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url) if resolved_webhook_url else None,
        "webhook_scheme": webhook_scheme,
        "webhook_url_returned": False,
        "raw_webhook_url_source_returned": False,
        "allow_insecure_http": allow_insecure_http,
        "timeout_seconds": timeout_seconds,
        "blockers": blockers,
        "warnings": warnings,
        "execution_policy": {
            "local_configuration_only": True,
            "notification_delivery_performed": False,
            "database_session_opened": False,
            "notification_claim_performed": False,
            "claim_token_returned": False,
            "webhook_url_required": require_webhook_url,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
        },
        "required_sender_contract": {
            "command": command,
            "supported_sender_commands": supported_sender_commands or [command],
            "supported_webhook_url_sources": ["argument", "environment", "file"],
            "default_scheme": "https",
            "timeout_seconds_min": 1,
            "timeout_seconds_max": 30,
        },
        "limitations": [
            limitation,
            "local_configuration_only",
            "does_not_send_webhook",
            "does_not_claim_notification",
            "does_not_open_database_session",
            "webhook_url_hash_only_returned",
            "not_secret_manager",
            "not_token_rotation",
            "not_alertmanager_delivery",
            "not_distributed_notification_worker_fleet",
            "raw_webhook_urls_not_returned",
            "raw_webhook_url_sources_not_returned",
        ],
    }

def _merge_counter_dict(target: dict[str, int], source: object) -> None:
    if not isinstance(source, dict):
        return
    for key, value in source.items():
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
            target[key] = target.get(key, 0) + value

def _validated_cli_webhook_url(webhook_url: str | None, *, allow_insecure_http: bool = False) -> tuple[str, ParseResult]:
    webhook_url_text = _required_trimmed_text(webhook_url, field_name="webhook_url", max_length=2048)
    parsed_url = urlparse(webhook_url_text)
    if parsed_url.scheme not in {"https", "http"} or not parsed_url.netloc:
        raise ValueError("webhook_url must be an absolute https URL")
    if parsed_url.scheme != "https" and not allow_insecure_http:
        raise ValueError("webhook_url must use https unless allow_insecure_http is true")
    return webhook_url_text, parsed_url

def _resolve_cli_webhook_url(
    *,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    require_value: bool,
    allow_insecure_http: bool = False,
) -> tuple[str | None, str | None]:
    sources = [
        source
        for source, value in (
            ("argument", webhook_url),
            ("environment", webhook_url_env),
            ("file", webhook_url_file),
        )
        if isinstance(value, str) and value.strip()
    ]
    if len(sources) > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if not sources:
        if require_value:
            raise ValueError("webhook_url is required")
        return None, None
    source = sources[0]
    if source == "argument":
        value = webhook_url
    elif source == "environment":
        env_name = _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
        value = os.environ.get(env_name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("webhook_url_env is unset or empty")
    else:
        file_path = _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=2048)
        try:
            value = Path(file_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise ValueError("webhook_url_file_unreadable") from exc
        if not value:
            raise ValueError("webhook_url_file_empty")
    webhook_url_text, _parsed_url = _validated_cli_webhook_url(value, allow_insecure_http=allow_insecure_http)
    return webhook_url_text, source

def _required_trimmed_text(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    normalized = value.strip()
    if len(normalized) > max_length:
        raise ValueError(f"{field_name} must be <= {max_length} characters")
    return normalized

def _optional_trimmed_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None

def _stable_hash_prefix(value: object, *, length: int = 16) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]

def _httpx_response_json_object(response: object) -> dict[str, object]:
    json_fn = getattr(response, "json", None)
    if not callable(json_fn):
        return {}
    try:
        payload = json_fn()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}

def _public_mapping(payload: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in payload.items()
        if not any(marker in key.lower() for marker in _SENSITIVE_KEY_MARKERS)
    }

def _nested_payload_writer_result(value: object) -> object | None:
    if not isinstance(value, dict):
        return None
    direct = value.get("payload_writer_result")
    if isinstance(direct, dict):
        return direct
    extraction = value.get("extraction_result")
    if isinstance(extraction, dict) and isinstance(extraction.get("payload_writer_result"), dict):
        return extraction.get("payload_writer_result")
    return None

def _nested_payload_written(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("payload_written") is True:
        return True
    extraction = value.get("extraction_result")
    return isinstance(extraction, dict) and extraction.get("payload_written") is True

def _nested_payload_bytes_read(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("payload_bytes_read") is True:
        return True
    extraction = value.get("extraction_result")
    return isinstance(extraction, dict) and extraction.get("payload_bytes_read") is True

__all__ = [
    "_httpx_response_json_object",
    "_merge_counter_dict",
    "_nested_payload_bytes_read",
    "_nested_payload_writer_result",
    "_nested_payload_written",
    "_notification_webhook_readiness_profile",
    "_optional_trimmed_text",
    "_public_mapping",
    "_resolve_cli_webhook_url",
]
