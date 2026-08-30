from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.process.runtime import (
    CliRuntimeConfigError,
    resolve_sandbox_provider,
    wrap_with_sandbox,
)


def test_resolve_sandbox_provider_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("AICHIVER_LLM_CLI_SANDBOX_PROVIDER", raising=False)
    assert resolve_sandbox_provider() == "none"
    assert resolve_sandbox_provider("none") == "none"


def test_resolve_sandbox_provider_rejects_known_but_unimplemented() -> None:
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("bubblewrap")
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("container")


def test_resolve_sandbox_provider_rejects_unknown() -> None:
    with pytest.raises(CliRuntimeConfigError, match="unknown"):
        resolve_sandbox_provider("firejail")


def test_wrap_with_sandbox_is_identity_for_none() -> None:
    argv = ["codex", "exec", "-"]
    assert wrap_with_sandbox(argv, provider="none") == argv
