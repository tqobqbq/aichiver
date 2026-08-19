"""Host-owned runtime wiring for the Site-AI MCP subprocess."""

from __future__ import annotations

import os
import re
from pathlib import Path

BROKER_SOCKET_ENV = "AICHIVER_SITE_AI_MCP_BROKER_SOCKET"
BROKER_TOKEN_ENV = "AICHIVER_SITE_AI_MCP_BROKER_TOKEN"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


def site_ai_mcp_pythonpath(
    *,
    scripts_root: str | os.PathLike[str] | None = None,
    runtime_source_root: str | os.PathLike[str] | None = None,
) -> str:
    """Return absolute import roots for the broker, independent of its cwd.

    Codex starts stdio MCP servers from the agent draft. Relative host values
    such as ``src:.`` therefore resolve inside the draft and can select an
    unrelated editable installation. Keep this value broker-only; the Codex
    adapter excludes every MCP environment name from model shell commands.
    """

    if runtime_source_root is not None:
        runtime = Path(runtime_source_root).expanduser()
        if not runtime.is_absolute() or runtime.is_symlink():
            raise ValueError(
                "MCP runtime source root must be an absolute plain directory"
            )
        runtime = runtime.resolve(strict=True)
        source_root = runtime / "src"
        package_root = source_root / "aichiver"
        if (
            source_root.is_symlink()
            or package_root.is_symlink()
            or not source_root.is_dir()
            or not package_root.is_dir()
        ):
            raise ValueError("MCP runtime source snapshot is incomplete")
        # A pinned production-source snapshot is self-contained.  Do not append
        # the mutable checkout merely because the configured scripts data root
        # lives there; scripts_root is data/configuration, not an import root.
        return str(source_root)

    source_root = Path(__file__).resolve(strict=True).parents[2]
    roots = [source_root]
    if scripts_root is not None and str(scripts_root).strip():
        scripts_parent = Path(scripts_root).expanduser().resolve(strict=False).parent
    else:
        scripts_parent = source_root.parent
    if scripts_parent not in roots:
        roots.append(scripts_parent)
    return os.pathsep.join(str(path) for path in roots)


def validated_site_ai_mcp_runtime_root(
    runtime_source_root: str | os.PathLike[str],
    *,
    runtime_source_sha256: str,
) -> Path:
    """Return a manifest-verified immutable production-source snapshot.

    The digest is part of the runtime binding, not report-only metadata.  This
    check also rejects added bytecode/cache entries because the reference
    manifest describes the complete allowed file and directory set.
    """

    if (
        not isinstance(runtime_source_sha256, str)
        or _SHA256_RE.fullmatch(runtime_source_sha256) is None
    ):
        raise ValueError("MCP runtime source digest is invalid")
    digest = runtime_source_sha256
    runtime = Path(runtime_source_root).expanduser()
    if not runtime.is_absolute() or runtime.is_symlink():
        raise ValueError("MCP runtime source root must be an absolute plain directory")
    runtime = runtime.resolve(strict=True)
    site_ai_mcp_pythonpath(runtime_source_root=runtime)

    # Import lazily so the ordinary live-checkout path remains a small runtime
    # wiring helper and to avoid coupling module import order to reference tools.
    from aichiver.site_ai.authoring.generation.reference import validate_agent_reference_tree

    snapshot = validate_agent_reference_tree(
        runtime,
        expected_sha256=digest,
    )
    if snapshot.get("sha256") != digest:
        raise ValueError("MCP runtime source digest does not match")
    return runtime


__all__ = [
    "BROKER_SOCKET_ENV",
    "BROKER_TOKEN_ENV",
    "site_ai_mcp_pythonpath",
    "validated_site_ai_mcp_runtime_root",
]
