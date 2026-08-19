from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.agents.codex.provider import (
    codex_shell_environment_exclusions,
    site_ai_codex_allowlisted_env,
)
from aichiver.site_ai.authoring.process.runtime import CliRuntimeConfigError


def test_codex_shell_environment_exclusions_keep_only_runtime_basics() -> None:
    env = {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "TERM": "xterm",
        "HOME": "/private/home",
        "CODEX_HOME": "/private/codex",
        "OPENAI_API_KEY": "secret",
        "AICHIVER_DATABASE_URL": "postgresql://secret",
    }

    excluded = codex_shell_environment_exclusions(
        env,
        extra=("AICHIVER_SITE_AI_MCP_APEX_ID",),
    )

    assert excluded == (
        "AICHIVER_DATABASE_URL",
        "AICHIVER_SITE_AI_MCP_APEX_ID",
        "CODEX_HOME",
        "HOME",
        "OPENAI_API_KEY",
    )
    assert "secret" not in repr(excluded)


@pytest.mark.parametrize(
    "environment_name",
    (
        "HOME",
        "CODEX_HOME",
        "PATH",
        "LANG",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "TMPDIR",
        "TZ",
        "SSL_CERT_FILE",
        "CODEX_CA_CERTIFICATES",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        # Reject case aliases too; platform environment handling is not
        # uniformly case-sensitive.
        "lang",
    ),
)
def test_codex_provider_environment_rejects_reserved_names_without_disclosure(
    environment_name: str,
) -> None:
    provider_secret = "provider-secret-8e2180"

    with pytest.raises(CliRuntimeConfigError, match="reference is reserved") as raised:
        site_ai_codex_allowlisted_env(
            home="/anonymous/home",
            codex_home="/anonymous/codex-home",
            base_env={environment_name: provider_secret},
            extra_env_names=(environment_name,),
        )

    assert environment_name not in str(raised.value)
    assert provider_secret not in str(raised.value)


@pytest.mark.parametrize("environment_name", ("MCP_TOKEN", "mcp_token"))
def test_codex_provider_environment_rejects_explicit_capability_collision_without_disclosure(
    environment_name: str,
) -> None:
    provider_secret = "provider-secret-2ca708"
    capability_secret = "capability-secret-91d054"

    with pytest.raises(CliRuntimeConfigError, match="explicit capability") as raised:
        site_ai_codex_allowlisted_env(
            home="/anonymous/home",
            codex_home="/anonymous/codex-home",
            base_env={environment_name: provider_secret},
            extra_env_names=(environment_name,),
            explicit_env={"MCP_TOKEN": capability_secret},
        )

    for private_literal in (
        environment_name,
        "MCP_TOKEN",
        provider_secret,
        capability_secret,
    ):
        assert private_literal not in str(raised.value)
