"""Edit live LLM profiles and scene policies; previews never invoke a model."""

from pathlib import Path
from shlex import join
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.authoring.adapters.claude_cli import claude_argv
from aichiver.authoring.adapters.codex_cli import codex_argv
from aichiver.authoring.execution import FALLBACK_CATEGORIES
from aichiver.authoring.execution_policy import (
    GENERATION_SCENES,
    SCENE_LABELS,
    CLIProfile,
    ExecutionPolicy,
    ExecutionPolicyRepository,
    Scene,
    default_profile,
)
from aichiver.authoring.llm import LLMRequest

router = APIRouter()


def command_preview(profile: CLIProfile) -> dict[str, str]:
    config = profile.llm_config()
    result = {}
    for resumed in (False, True):
        session = "{session_id}" if resumed else None
        if profile.adapter == "codex":
            argv = codex_argv(
                command=config.executable,
                model=config.model,
                effort=config.effort,
                schema=Path("{schema_file}"),
                final=Path("{result_file}"),
                session=session,
                extra_args=config.extra_args,
            )
        else:
            argv = claude_argv(
                LLMRequest(
                    workspace=Path("."),
                    prompt="",
                    schema={},
                    config=config,
                    deadline=0,
                    continuation=session,
                )
            )
            argv[argv.index("--json-schema") + 1] = "{schema_json}"
        result["resume" if resumed else "new"] = join(argv)
    return result


def configuration_payload(policy: ExecutionPolicy) -> dict[str, object]:
    cli_types = []
    for adapter in ("codex", "claude"):
        defaults = default_profile(adapter)
        template = defaults.model_copy(
            update={
                "command": "{codex_command}"
                if adapter == "codex"
                else "{claudecode_command}",
                "model": "{model}",
                "effort": "{effort}",
            }
        )
        cli_types.append(
            {
                "id": adapter,
                "label": "Codex CLI" if adapter == "codex" else "Claude Code CLI",
                "defaults": defaults.model_dump(mode="json"),
                "templates": command_preview(template),
                "efforts": ["low", "medium", "high", "xhigh", "max"],
            }
        )
    return {
        "policy": policy.model_dump(mode="json"),
        "cli_types": cli_types,
        "scenes": [
            {
                "id": scene.value,
                "label": SCENE_LABELS[scene],
                "session_supported": scene in GENERATION_SCENES,
                "review_supported": scene in GENERATION_SCENES,
            }
            for scene in Scene
        ],
        "fallback_categories": sorted(FALLBACK_CATEGORIES),
    }


@router.get("/llm-config")
def get_llm_config(db: Annotated[Session, Depends(db_session)]) -> dict[str, object]:
    return configuration_payload(ExecutionPolicyRepository().read(db))


@router.put("/llm-config")
def save_llm_config(
    payload: ExecutionPolicy, db: Annotated[Session, Depends(db_session)]
) -> dict[str, object]:
    policy = ExecutionPolicyRepository().save(db, payload)
    db.commit()
    return configuration_payload(policy)


@router.post("/llm-config/preview")
def preview_llm_config(profile: CLIProfile) -> dict[str, str]:
    return command_preview(profile)
