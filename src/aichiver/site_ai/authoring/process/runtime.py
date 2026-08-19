"""Generic authoring CLI runtime policy."""

from __future__ import annotations

import os


class CliRuntimeConfigError(ValueError):
    pass


SANDBOX_PROVIDER_ENV = "AICHIVER_LLM_CLI_SANDBOX_PROVIDER"
SANDBOX_PROVIDER_PROFILE = "aichiver-outer-sandbox-provider-v1"
_SUPPORTED_SANDBOX_PROVIDERS = frozenset({"none"})
_KNOWN_SANDBOX_PROVIDERS = frozenset({"none", "container", "bubblewrap"})


def resolve_sandbox_provider(raw: str | None = None) -> str:
    """Resolve the only implemented outer sandbox, failing closed otherwise."""

    value = (
        raw if raw is not None else os.environ.get(SANDBOX_PROVIDER_ENV, "")
    ).strip().lower() or "none"
    if value in _SUPPORTED_SANDBOX_PROVIDERS:
        return value
    if value in _KNOWN_SANDBOX_PROVIDERS:
        raise CliRuntimeConfigError(
            f"{SANDBOX_PROVIDER_ENV}={value!r} is not enabled in v1 (design section 13.7); use 'none'"
        )
    raise CliRuntimeConfigError(f"unknown {SANDBOX_PROVIDER_ENV}: {value!r}")


def build_sandbox_provider_status(raw: str | None = None) -> dict[str, object]:
    value = (
        raw if raw is not None else os.environ.get(SANDBOX_PROVIDER_ENV, "")
    ).strip().lower() or "none"
    try:
        resolved = resolve_sandbox_provider(value)
    except CliRuntimeConfigError as exc:
        return {
            "profile": SANDBOX_PROVIDER_PROFILE,
            "status": "unsupported",
            "provider": value,
            "outer_sandbox_enabled": False,
            "fail_closed": True,
            "supported_providers": sorted(_SUPPORTED_SANDBOX_PROVIDERS),
            "known_providers": sorted(_KNOWN_SANDBOX_PROVIDERS),
            "limitations": ["unsupported_outer_sandbox_provider_fail_closed"],
            "error_kind": type(exc).__name__,
            "message": str(exc),
        }
    return {
        "profile": SANDBOX_PROVIDER_PROFILE,
        "status": "configured",
        "provider": resolved,
        "outer_sandbox_enabled": False,
        "fail_closed": True,
        "runtime_boundary": "local_process_cli",
        "supported_providers": sorted(_SUPPORTED_SANDBOX_PROVIDERS),
        "known_providers": sorted(_KNOWN_SANDBOX_PROVIDERS),
        "limitations": [
            "outer_sandbox_provider_none_only",
            "no_os_container_sandbox",
            "no_global_network_egress_policy",
        ],
    }


def wrap_with_sandbox(argv: list[str], *, provider: str | None = None) -> list[str]:
    """Validate the outer sandbox policy and return its command."""

    resolve_sandbox_provider(provider)
    return argv
