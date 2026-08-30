"""No-model proof of the direct Codex authoring capability profile."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from aichiver.site_ai.authoring.agents.codex import provider
from aichiver.site_ai.authoring.agents.codex.native_runtime import (
    _resolve_native_codex_helper,
)
from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_PERMISSION_PROFILE,
    _site_ai_codex_permission_profile_config,
)
from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)


_CANARY_SCRIPT = """\
set -eu
umask 077
printf 'candidate\\n' > "$AICHIVER_CANDIDATE_ROOT/.aichiver-preflight-write"
printf 'proposal\\n' > "$AICHIVER_KNOWLEDGE_PROPOSAL_ROOT/.aichiver-preflight-write"
"$AICHIVER_PREFLIGHT_PSQL" --dbname "$DATABASE_URL" \\
  -X --no-password --set=ON_ERROR_STOP=1 \\
  --tuples-only --no-align --command 'SELECT 1' \\
  > "$AICHIVER_CANDIDATE_ROOT/.aichiver-preflight-sql"
"""


def _codex_permission_profile_status(
    binary_path: str | os.PathLike[str],
    *,
    direct_capabilities: DirectAuthoringCapabilities | None,
    runner=subprocess.run,
    authoring_cgroup_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    """Run filesystem and production-SQL canaries inside ``codex sandbox``."""

    cgroup_root = Path(authoring_cgroup_root or "").expanduser()
    if not cgroup_root.is_absolute():
        return _not_ready("authoring_cgroup_root_unavailable")
    if not isinstance(direct_capabilities, DirectAuthoringCapabilities):
        return _not_ready("direct_authoring_capabilities_unavailable")
    raw_psql = shutil.which("psql")
    if not raw_psql:
        return _not_ready("psql_unavailable")
    # Preserve the executable entry path: Debian's ``psql`` is an argv[0]-
    # sensitive symlink to pg_wrapper and stops being psql when resolved.
    psql = Path(os.path.abspath(raw_psql))
    if not psql.is_file() or not os.access(psql, os.X_OK):
        return _not_ready("psql_unavailable")

    try:
        helper = _resolve_native_codex_helper(binary_path)
        with tempfile.TemporaryDirectory(
            prefix="aichiver-direct-preflight-"
        ) as raw_root:
            root = Path(raw_root)
            home = root / "home"
            workspace = root / "candidate"
            proposal = root / "proposal"
            history = root / "history"
            for path in (home, workspace, proposal, history):
                path.mkdir(mode=0o700)
            config_path = home / "config.toml"
            config_path.write_text("", encoding="utf-8")
            config_path.chmod(0o600)

            access = direct_capabilities.bind(
                candidate_workspace=workspace,
                knowledge_proposal_workspace=proposal,
                run_root=history,
            )
            profile_name = (
                "aichiver_site_ai_preflight_" + secrets.token_hex(16)
            )
            config, audit = _site_ai_codex_permission_profile_config(
                sandbox="workspace-write",
                native_helper=helper,
                discover_rtk=False,
                profile_name=profile_name,
                network_enabled=access.network_enabled,
                additional_read_paths=access.read_paths,
                additional_write_paths=(proposal,),
                allowed_network_domains=access.network_domains,
                allowed_unix_sockets=access.unix_sockets,
            )
            environment = provider.site_ai_codex_allowlisted_env(
                home=str(root),
                codex_home=str(home),
                explicit_env={
                    **access.environment,
                    "AICHIVER_PREFLIGHT_PSQL": str(psql),
                },
            )
            argv = [
                str(helper),
                "sandbox",
                "--cd",
                str(workspace),
                "--permission-profile",
                profile_name,
                "--config",
                config,
                "/bin/sh",
                "-c",
                _CANARY_SCRIPT,
            ]
            completed = runner(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                env=environment,
                cwd=str(workspace),
            )
            candidate_write = _marker_matches(
                workspace / ".aichiver-preflight-write",
                b"candidate\n",
            )
            proposal_write = _marker_matches(
                proposal / ".aichiver-preflight-write",
                b"proposal\n",
            )
            # ``codex sandbox`` may consume child stdout.  Keep the SQL proof
            # inside this private, disposable candidate and validate the exact
            # query result from the host instead of trusting transport output
            # or a zero exit status alone.
            sql_ready = (
                getattr(completed, "returncode", 1) == 0
                and _marker_matches(
                    workspace / ".aichiver-preflight-sql",
                    b"1\n",
                )
            )
            checks = {
                "candidate_workspace_writable": candidate_write,
                "knowledge_proposal_workspace_writable": proposal_write,
                "direct_production_sql": sql_ready,
                "direct_read_inputs_available": all(
                    path.exists() and not path.is_symlink()
                    for path in access.read_paths
                ),
                "raw_packfile_path_available": (
                    direct_capabilities.artifact_packfile_root in access.read_paths
                    and direct_capabilities.artifact_packfile_root.is_dir()
                ),
                "direct_network_enabled": (
                    audit.get("direct_network_enabled") is True
                ),
                "unrestricted_network": access.network_domains == ("*",),
                "custom_mcp_servers_absent": audit.get("custom_mcp_servers") == 0,
                "cgroup_containment_configured": True,
            }
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        return _not_ready(_failure_reason(exc))

    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
        "checks": checks,
        "audit": audit,
        **(
            {}
            if all(checks.values())
            else {"reason": "direct_capability_canary_failed"}
        ),
    }


def _marker_matches(path: Path, expected: bytes) -> bool:
    try:
        return not path.is_symlink() and path.read_bytes() == expected
    except OSError:
        return False


def _failure_reason(error: BaseException) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        return "codex_sandbox_canary_timed_out"
    return "codex_sandbox_canary_unavailable"


def _not_ready(reason: str) -> dict[str, object]:
    return {
        "status": "not_ready",
        "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
        "reason": reason,
    }


__all__ = ["_codex_permission_profile_status"]
