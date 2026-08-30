"""Generic authoring CLI runtime policy."""

from __future__ import annotations

import os


class CliRuntimeConfigError(ValueError):
    pass


SANDBOX_PROVIDER_ENV = "AICHIVER_LLM_CLI_SANDBOX_PROVIDER"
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


def wrap_with_sandbox(argv: list[str], *, provider: str | None = None) -> list[str]:
    """Validate the outer sandbox policy and return its command."""

    resolve_sandbox_provider(provider)
    return argv
