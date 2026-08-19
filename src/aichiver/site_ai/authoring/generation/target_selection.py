"""Strict target selection over a host-built, read-only package catalog."""

from __future__ import annotations

import logging
import re
import shutil
import sys
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

import aichiver.site_ai.authoring.agents.codex.home as codex_home
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn
from aichiver.site_ai.package.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
)

import aichiver.site_ai.authoring.generation.provider as generation_provider
from .constraints import nondefault_package_id
from .errors import AgentGenerationError


_LOGGER = logging.getLogger(__name__)
_TARGET_SELECTION_RE = re.compile(
    r"(?:none|create|reuse:(-?[1-9][0-9]{0,9}))\Z"
)
TARGET_SELECTION_OUTPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["finish"]},
        "reason": {
            "type": "string",
            "pattern": r"^(?:none|create|reuse:-?[1-9][0-9]{0,9})$",
            "maxLength": 32,
        },
        "payload_json": {"type": "string", "enum": ["{}"]},
    },
    "required": ["action", "reason", "payload_json"],
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class AgentTargetSelection:
    choice: Literal["none", "create", "reuse"]
    package_id: int | None
    metrics: dict[str, object]


def run_agent_target_selection(
    *,
    workspace: str | Path,
    prompt: str,
    agent_turn: AgentTurn | None = None,
    provider: str | None = None,
) -> AgentTargetSelection:
    """Ask the CLI model for one strict, bounded package target decision.

    ``workspace`` is a host-built, read-only catalog containing only verified
    active package snapshots.  The model cannot create a package row; the
    workflow runner performs that allocation later under its claim CAS.
    """

    catalog = Path(workspace).expanduser()
    if catalog.is_symlink():
        raise AgentGenerationError("target catalog workspace must not be a symlink")
    try:
        catalog = catalog.resolve(strict=True)
    except OSError as exc:
        raise AgentGenerationError("target catalog workspace is unavailable") from exc
    if not catalog.is_dir():
        raise AgentGenerationError("target catalog workspace is not a directory")
    try:
        assert_no_symlinks(catalog, label="target catalog")
    except (OSError, PathSafetyError) as exc:
        raise AgentGenerationError("target catalog workspace is unsafe") from exc
    if not isinstance(prompt, str) or not prompt.strip():
        raise AgentGenerationError("target selection prompt is required")

    provider_name = generation_provider.resolve_cli_provider_name(provider)
    isolated_home: Path | None = None
    model_workspace = catalog
    try:
        if agent_turn is None:
            agent_turn = generation_provider.resolve_agent_turn_for_run(provider_name)
            if provider_name == "codex":
                runtime = codex_home.prepare_site_ai_codex_runtime()
                isolated_home = runtime["codex_home"]
                model_workspace = runtime["workspace"]
                _copy_target_catalog(catalog, model_workspace)
                agent_turn = partial(
                    agent_turn,
                    codex_home=isolated_home,
                    anonymous_cli_runtime=True,
                )
        result = agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=model_workspace,
            resume_session=None,
            prompt=prompt,
            output_schema=TARGET_SELECTION_OUTPUT_SCHEMA,
            add_dirs=None,
            mcp_env={},
            timeout=generation_provider.autonomous_session_timeout_seconds(),
        )
        envelope = result.envelope
        raw = str(envelope.reason)
        match = _TARGET_SELECTION_RE.fullmatch(raw)
        if (
            envelope.action != "finish"
            or envelope.payload_json != "{}"
            or match is None
        ):
            raise AgentGenerationError(
                "target selector returned an invalid bounded decision"
            )
        if raw == "none":
            choice: Literal["none", "create", "reuse"] = "none"
            package_id = None
        elif raw == "create":
            choice = "create"
            package_id = None
        else:
            choice = "reuse"
            package_id = nondefault_package_id(int(match.group(1)))
        return AgentTargetSelection(
            choice=choice,
            package_id=package_id,
            metrics=dict(result.metrics),
        )
    finally:
        if isolated_home is not None:
            primary_error = sys.exception()
            try:
                codex_home.cleanup_site_ai_codex_home(isolated_home)
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving the primary target-selection error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


def _copy_target_catalog(source: Path, destination: Path) -> None:
    """Materialize one read-only catalog inside an anonymous Codex workspace."""

    if destination.is_symlink() or not destination.is_dir():
        raise AgentGenerationError("anonymous target catalog workspace is invalid")
    if any(destination.iterdir()):
        raise AgentGenerationError("anonymous target catalog workspace is not empty")
    try:
        for item in sorted(source.rglob("*"), key=lambda path: path.parts):
            relative = item.relative_to(source)
            target = destination.joinpath(*relative.parts)
            if item.is_symlink():
                raise AgentGenerationError("target catalog contains a symlink")
            if item.is_dir():
                target.mkdir(mode=0o700)
                continue
            if not item.is_file():
                raise AgentGenerationError("target catalog contains a special file")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(item, target, follow_symlinks=False)
            target.chmod(0o400)
        directories = [
            destination,
            *(path for path in destination.rglob("*") if path.is_dir()),
        ]
        for directory in sorted(
            directories,
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            directory.chmod(0o500)
    except AgentGenerationError:
        raise
    except OSError as exc:
        raise AgentGenerationError(
            "anonymous target catalog materialization failed"
        ) from exc



__all__ = [
    "AgentTargetSelection",
    "TARGET_SELECTION_OUTPUT_SCHEMA",
    "run_agent_target_selection",
]
