#!/usr/bin/env python3
"""Probe the selected local Codex provider without issuing a valid model request.

The probe inherits the selected provider, credential reference, and transport
from the local Codex configuration. It sends an intentionally invalid empty
Responses API request. A normal provider should reject it promptly with a
request-validation 4xx; authentication, transport, throttling, and upstream 5xx
responses are reported as not ready. No endpoint, credential, or response body
is emitted.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_PROFILE = "aichiver-codex-provider-readiness-v1"
_ASSIGNMENT = re.compile(r"""^\s*(?:export\s+)?([A-Za-z_]\w*)=["']?([^"'\s\\]+)""")
_VALIDATION_REJECTION_STATUSES = frozenset({400, 422})


def _codex_home(value: str | Path | None = None) -> Path:
    raw = value if value is not None else os.environ.get("CODEX_HOME")
    return Path(raw or (Path.home() / ".codex")).expanduser().resolve()


def _transport_environment(home: Path) -> dict[str, str]:
    """Mirror Codex: ~/.codex/.env assignments win, except CODEX_* names."""

    path = home / ".env"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else ()
    loaded = {
        match.group(1): match.group(2)
        for match in map(_ASSIGNMENT.match, lines)
        if match and not match.group(1).upper().startswith("CODEX_")
    }
    return {**os.environ, **loaded}


def _ssl_context(transport: dict[str, str]) -> ssl.SSLContext:
    ca_file = transport.get("CODEX_CA_CERTIFICATE") or transport.get(
        "SSL_CERT_FILE"
    )
    ca_directory = transport.get("SSL_CERT_DIR")
    return ssl.create_default_context(
        cafile=ca_file or None,
        capath=ca_directory or None,
    )


def _proxy_handler(transport: dict[str, str]) -> urllib.request.ProxyHandler:
    proxies: dict[str, str] = {}
    http_proxy = transport.get("HTTP_PROXY") or transport.get("http_proxy")
    https_proxy = transport.get("HTTPS_PROXY") or transport.get("https_proxy")
    all_proxy = transport.get("ALL_PROXY") or transport.get("all_proxy")
    if http_proxy or all_proxy:
        proxies["http"] = http_proxy or all_proxy or ""
    if https_proxy or all_proxy:
        proxies["https"] = https_proxy or all_proxy or ""
    return urllib.request.ProxyHandler(proxies)


def _result(
    *,
    provider_name: str | None,
    status: str,
    reason: str,
    elapsed_seconds: float,
    http_status: int | None = None,
) -> dict[str, Any]:
    return {
        "profile": _PROFILE,
        "provider_name": provider_name,
        "status": status,
        "reason": reason,
        "http_status": http_status,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "valid_model_request_sent": False,
        "response_body_retained": False,
        "endpoint_exposed": False,
        "credential_exposed": False,
    }


def probe_selected_codex_provider(
    *,
    codex_home: str | Path | None = None,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    started = time.monotonic()
    home = _codex_home(codex_home)
    try:
        config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return _result(
            provider_name=None,
            status="not_ready",
            reason="codex_config_unavailable",
            elapsed_seconds=time.monotonic() - started,
        )
    provider_name = config.get("model_provider")
    providers = config.get("model_providers")
    provider = (
        providers.get(provider_name)
        if isinstance(provider_name, str) and isinstance(providers, dict)
        else None
    )
    if not isinstance(provider, dict):
        return _result(
            provider_name=(provider_name if isinstance(provider_name, str) else None),
            status="not_ready",
            reason="selected_provider_unavailable",
            elapsed_seconds=time.monotonic() - started,
        )
    base_url = provider.get("base_url")
    env_key = provider.get("env_key")
    wire_api = provider.get("wire_api")
    managed_auth = provider.get("requires_openai_auth") is True
    if wire_api != "responses":
        return _result(
            provider_name=provider_name,
            status="not_ready",
            reason="selected_provider_contract_unsupported",
            elapsed_seconds=time.monotonic() - started,
        )
    if managed_auth:
        # Token refresh, endpoint selection, and request signing belong to the
        # Codex client. Reimplementing them in an experiment probe would no
        # longer inherit the selected local transport faithfully.
        return _result(
            provider_name=provider_name,
            status="unverified",
            reason="provider_uses_codex_managed_auth",
            elapsed_seconds=time.monotonic() - started,
        )
    if (
        not isinstance(base_url, str)
        or not base_url.strip()
        or not isinstance(env_key, str)
        or not env_key
    ):
        return _result(
            provider_name=provider_name,
            status="not_ready",
            reason="selected_provider_contract_unsupported",
            elapsed_seconds=time.monotonic() - started,
        )
    credential = os.environ.get(env_key)
    if not credential:
        return _result(
            provider_name=provider_name,
            status="not_ready",
            reason="selected_provider_credential_unavailable",
            elapsed_seconds=time.monotonic() - started,
        )
    try:
        transport = _transport_environment(home)
        opener = urllib.request.build_opener(
            _proxy_handler(transport),
            urllib.request.HTTPSHandler(context=_ssl_context(transport)),
        )
        request = urllib.request.Request(
            base_url.rstrip("/") + "/responses",
            data=b"{}",
            headers={
                "Authorization": f"Bearer {credential}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                response.read(1)
                http_status = int(response.status)
        except urllib.error.HTTPError as exc:
            http_status = int(exc.code)
            # Close without retaining or exposing the provider response body.
            exc.close()
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return _result(
            provider_name=provider_name,
            status="not_ready",
            reason=f"provider_transport_{type(exc).__name__}",
            elapsed_seconds=time.monotonic() - started,
        )

    elapsed = time.monotonic() - started
    if http_status in _VALIDATION_REJECTION_STATUSES:
        return _result(
            provider_name=provider_name,
            status="ready",
            reason="invalid_request_rejected_by_provider",
            http_status=http_status,
            elapsed_seconds=elapsed,
        )
    if http_status in {401, 403}:
        reason = "provider_authentication_rejected"
    elif http_status == 429:
        reason = "provider_rate_limited"
    elif 500 <= http_status <= 599:
        reason = "provider_upstream_unavailable"
    elif 200 <= http_status <= 299:
        reason = "provider_accepted_invalid_request"
    else:
        reason = "provider_unexpected_http_status"
    return _result(
        provider_name=provider_name,
        status="not_ready",
        reason=reason,
        http_status=http_status,
        elapsed_seconds=elapsed,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--codex-home", type=Path)
    parser.add_argument("--timeout-seconds", type=float, default=10.0)
    args = parser.parse_args()
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    result = probe_selected_codex_provider(
        codex_home=args.codex_home,
        timeout_seconds=args.timeout_seconds,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] in {"ready", "unverified"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
