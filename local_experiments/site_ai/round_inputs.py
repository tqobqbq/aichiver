"""Freeze one experiment's initial inputs before any authoring turn starts."""

from __future__ import annotations

import json
import shutil
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    default_execution_policy,
)
from aichiver.authoring.generation.prompts import PROMPT_PROFILE
from aichiver.authoring.global_notes import read_shared_global_notes
from aichiver.authoring.llm import LLMConfig
from local_experiments.site_ai.notes import frozen_notes_turn

if TYPE_CHECKING:
    from aichiver.authoring.service import AuthoringService


@dataclass(frozen=True, slots=True)
class FrozenRoundInputs:
    llm: LLMConfig
    execution_policy: ExecutionPolicy
    build_prompt: str
    repair_prompt: str
    discovery_prompt: Callable[..., str]
    prompt_profile: str
    source_root: Path
    initial_data_root: Path
    initial_data_json: str
    notes_baseline: str
    notes_draft_root: Path | None

def freeze_round_inputs(
    service: AuthoringService,
    *,
    repo_root: Path,
    source_baseline: Path,
    inputs_root: Path,
    initial_data: Mapping[str, Any],
    initial_packfile_root: Path | None = None,
    notes_draft_root: Path | None = None,
    reuse_existing: bool = False,
    resume_notes: bool = False,
) -> FrozenRoundInputs:
    """Bind Discovery, generation and repair to the same captured inputs.

    The formal source copy contains only the current input tree. It becomes the
    model's readable source/tool/knowledge tree, rather than merely an audit copy
    while the model still reads changing checkout files. Initial capture bytes
    and metadata are retained separately; new round-local database and artifact
    facts remain normal outputs of authoring and validation.
    """

    root = inputs_root.absolute()
    resuming = reuse_existing and root.exists()
    if not resuming:
        root.mkdir(parents=True, exist_ok=False)
    elif root.is_symlink() or not root.is_dir():
        raise ValueError("existing round inputs must be a plain directory")
    sources = root / "source"
    data = root / "initial-data"
    config = service.llm_config
    execution_policy = default_execution_policy(config, service._turn_timeout_seconds)
    capabilities = service.direct_capabilities
    initial_data_json = json.dumps(
        dict(initial_data), ensure_ascii=False, allow_nan=False, indent=2,
        sort_keys=True,
    ) + "\n"

    descriptor = {
        "adapter": config.adapter,
        "model": config.model,
        "effort": config.effort,
        "prompt_profile": PROMPT_PROFILE,
        "execution_policy": execution_policy.model_dump(mode="json"),
    }
    if resuming:
        # A restart may change a transient proxy endpoint, but cannot silently
        # start a new experiment over the existing candidate and notes.
        try:
            matches = (
                json.loads((root / "configuration.json").read_text()) == descriptor
                and (root / "prompt-authoring.md").read_text() == service.build_prompt
                and (root / "prompt-repair.md").read_text() == service.repair_prompt
                and (data / "inputs.json").read_text() == initial_data_json
                and sources.is_dir()
                and (data / "packfiles").is_dir()
            )
        except (OSError, ValueError) as error:
            raise ValueError("existing frozen round inputs are incomplete") from error
        if not matches:
            raise ValueError("existing frozen round inputs do not match this round")
    else:
        data.mkdir()
        # Only the current input tree is copied; no experiment history is
        # exposed. A restart uses this same tree without recopying the checkout.
        _copy_input_tree(source_baseline, sources)
        packfiles = initial_packfile_root or capabilities.artifact_packfile_root
        if packfiles.is_dir():
            _copy_input_tree(packfiles, data / "packfiles")
        else:
            (data / "packfiles").mkdir()
        (data / "inputs.json").write_text(initial_data_json, encoding="utf-8")
        (root / "prompt-authoring.md").write_text(service.build_prompt, encoding="utf-8")
        (root / "prompt-repair.md").write_text(service.repair_prompt, encoding="utf-8")

    def source_path(path: Path) -> Path:
        return sources / path.relative_to(repo_root)

    frozen_capabilities = replace(
        capabilities,
        source_read_paths=tuple(map(source_path, capabilities.source_read_paths)),
        approved_knowledge_root=source_path(capabilities.approved_knowledge_root),
        proxy_tool_path=source_path(capabilities.proxy_tool_path),
        candidate_tool_path=source_path(capabilities.candidate_tool_path),
        evidence_tool_path=source_path(capabilities.evidence_tool_path),
    )
    frozen = FrozenRoundInputs(
        llm=config,
        execution_policy=execution_policy,
        build_prompt=service.build_prompt,
        repair_prompt=service.repair_prompt,
        discovery_prompt=service.discovery_prompt,
        prompt_profile=PROMPT_PROFILE,
        source_root=sources,
        initial_data_root=data,
        initial_data_json=initial_data_json,
        notes_baseline=read_shared_global_notes(
            frozen_capabilities.approved_knowledge_root,
        ),
        notes_draft_root=notes_draft_root,
    )
    if not resuming:
        (root / "configuration.json").write_text(
            json.dumps(
                descriptor, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True,
            ) + "\n",
            encoding="utf-8",
        )
        _make_read_only(root)
    service.llm_config = frozen.llm
    service.executor.policy = lambda: frozen.execution_policy
    service.build_prompt = frozen.build_prompt
    service.repair_prompt = frozen.repair_prompt
    service.discovery_prompt = frozen.discovery_prompt
    service.direct_capabilities = frozen_capabilities
    service.notes_turn = frozen_notes_turn(
        frozen_capabilities.approved_knowledge_root, draft_root=notes_draft_root,
        resume=resuming or resume_notes,
    )
    return frozen


def _copy_input_tree(source: Path, destination: Path) -> None:
    """Copy plain input files and reject links to changing external state."""

    if source.is_symlink() or not source.is_dir():
        raise ValueError("round input root must be a plain directory")
    for path in source.rglob("*"):
        mode = path.lstat().st_mode
        if not stat.S_ISDIR(mode) and not stat.S_ISREG(mode):
            raise ValueError(f"round inputs must be plain files: {path}")
    shutil.copytree(source, destination)


def _make_read_only(root: Path) -> None:
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        path.chmod(0o555 if path.is_dir() else 0o444)
    root.chmod(0o555)
