from __future__ import annotations

from aichiver.site_ai.authoring.agents.codex.provider import (
    codex_shell_environment_exclusions,
    site_ai_codex_allowlisted_env,
)


def test_provider_environment_inherits_proxy_and_explicit_direct_capabilities() -> None:
    base = {
        "PATH": "/usr/bin",
        "HTTPS_PROXY": "http://proxy.internal:8080",
        "HOST_ONLY_SECRET": "hidden",
    }
    direct = {
        "AICHIVER_DATABASE_URL": "postgresql://author:secret@db/aichiver",
        "AICHIVER_CANDIDATE_ROOT": "/srv/candidate",
    }

    environment = site_ai_codex_allowlisted_env(
        home="/srv/home",
        codex_home="/srv/home/codex",
        base_env=base,
        explicit_env=direct,
    )
    excluded = codex_shell_environment_exclusions(
        environment,
        visible={*direct, "HTTPS_PROXY"},
    )

    assert environment["HTTPS_PROXY"] == base["HTTPS_PROXY"]
    assert environment["AICHIVER_DATABASE_URL"] == direct["AICHIVER_DATABASE_URL"]
    assert "HOST_ONLY_SECRET" not in environment
    assert "AICHIVER_DATABASE_URL" not in excluded
    assert "HTTPS_PROXY" not in excluded
