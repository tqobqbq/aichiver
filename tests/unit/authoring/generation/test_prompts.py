"""Prompt composition and live references; semantic ownership is reviewed in the sources."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

import site_package_sdk as sdk
from site_package_sdk import aio
from migagent import AgentRequest
from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.prompts import (
    PROMPT_SECTIONS,
    platform_schema_policy,
    terminal_policy,
    authoring_request,
)
from aichiver.authoring.generation.terminal import ControlEnvelope, RuntimeRepairEnvelope
from aichiver.authoring.generation.target_catalog import discovery_request
from aichiver.authoring.sdk_reference import sdk_reference

ROOT = Path(__file__).resolve().parents[4]
QUICKSTART = ROOT / "docs" / "site-ai-authoring-quickstart.md"
PRINCIPLES = "Frozen operator principles."
# module.function references; file names such as periodic.py are not calls.
_SDK_CALL = re.compile(r"\b(auth|db|http|browser|archive|urls|packages|periodic|learning|current)\.(?!py\b|json\b)([a-z_]+)\b")
_CONTEXT = "TARGET CONTEXT (untrusted JSON data): "


def _prompts(**options) -> AgentRequest:
    context = {
        "apex_domain": "example.test", "apex_domain_id": 7,
        "target_package_id": 9, "operation": "create",
    }
    for name in tuple(options):
        if name not in {"validation_summary", "allow_resume", "sections", "scene"}:
            context[name] = options.pop(name)
    return authoring_request(cwd=ROOT, **{
        "design_principles": PRINCIPLES, "task_context": context, **options,
    })


def test_generated_package_turns_layer_system_sections_and_stage_prompt() -> None:
    req = _prompts()
    sys_text = req.system_prompt or ""
    order = [sys_text.index(PROMPT_SECTIONS[name]) for name in (
        "role", "clean_room", "tools", "package",
    )]
    assert order == sorted(order)
    assert sys_text.count(PRINCIPLES) == 1
    assert sys_text.index(PRINCIPLES) < sys_text.index(platform_schema_policy())
    assert PROMPT_SECTIONS["package_zero"] not in sys_text
    assert req.prompt.rsplit(_CONTEXT, 1)[1].startswith("{")
    assert PRINCIPLES not in req.prompt and PROMPT_SECTIONS["tools"] not in req.prompt
    for scene in ("validation_repair", "review_revision", "activation_repair", "runtime_diagnosis"):
        assert PROMPT_SECTIONS[scene] not in sys_text
        assert PROMPT_SECTIONS[scene] not in req.prompt


@pytest.mark.parametrize(("options", "scene"), [
    ({"validation_summary": {"type": "ValueError", "message": "m"}}, "validation_repair"),
    ({"review_instruction": "Keep the captions."}, "review_revision"),
    ({"review_instruction": "prepare() failed on production", "scene": "activation_repair"}, "activation_repair"),
    ({"runtime_error": {"type": "KeyError"}, "allow_resume": True}, "runtime_diagnosis"),
])
def test_stage_prompt_carries_only_its_scene_terminal_and_context(options, scene) -> None:
    turn = _prompts(**options)
    assert turn.system_prompt is not None
    assert PRINCIPLES in turn.system_prompt and platform_schema_policy() in turn.system_prompt
    assert turn.prompt.startswith(PROMPT_SECTIONS[scene])
    assert PRINCIPLES not in turn.prompt and PROMPT_SECTIONS["tools"] not in turn.prompt
    context = json.loads(turn.prompt.split(_CONTEXT, 1)[1])
    assert set(options) - {"allow_resume", "scene"} <= set(context)


def test_terminal_policy_names_exactly_the_schema_actions() -> None:
    for allow_resume in (False, True):
        actions = tuple((RuntimeRepairEnvelope if allow_resume else ControlEnvelope).model_json_schema()["properties"]["action"]["enum"])
        text = terminal_policy(actions, bindings=True)
        assert all(f"- {action} " in text for action in actions)
        assert all(field in text for field in ControlEnvelope.model_json_schema()["properties"])
    assert "- resume " not in _prompts().prompt
    assert "- resume " in _prompts(runtime_error={"type": "KeyError"}, allow_resume=True).prompt


@pytest.mark.parametrize(("operation", "binds"), [("create", True), ("reuse", True), ("repair", False)])
def test_only_creation_and_reuse_may_bind_apexes(operation: str, binds: bool) -> None:
    assert ("bind_apexes is always empty" in _prompts(operation=operation).prompt) is not binds


def test_package_zero_repair_keeps_its_shared_scope() -> None:
    req = _prompts(target_package_id=0, operation="repair", runtime_error={"type": "RuntimeFailureBatch"},
                   allow_resume=True)
    assert req.system_prompt is not None
    assert req.system_prompt.startswith(PROMPT_SECTIONS["package_zero"])
    for generic in ("role", "package"):
        assert PROMPT_SECTIONS[generic] not in req.system_prompt
    assert "bind_apexes is always empty" in req.prompt
    assert req.system_prompt.count(PRINCIPLES) == 1
    assert req.prompt.startswith(PROMPT_SECTIONS["runtime_diagnosis"])


def test_target_context_is_the_untrusted_json_tail() -> None:
    full = _prompts(review_instruction='repair the "parser"\n保留内容', discovery_reason="media host").prompt
    payload = json.loads(full.rsplit(_CONTEXT, 1)[1])
    assert payload == {
        "apex_domain": "example.test", "apex_domain_id": 7, "target_package_id": 9, "operation": "create",
        "review_instruction": 'repair the "parser"\n保留内容', "discovery_reason": "media host",
    }


@pytest.mark.parametrize("package_id", (0, 9))
def test_platform_protection_tracks_metadata(package_id: int) -> None:
    from sqlalchemy import Table

    from aichiver.db.models import Base

    added = Table("test_new_platform_table", Base.metadata, schema="platform_test")
    try:
        sys_text = _prompts(target_package_id=package_id).system_prompt or ""
        for name in Base.metadata.tables:
            assert json.dumps(name) in sys_text
    finally:
        Base.metadata.remove(added)


def _model_texts() -> dict[str, str]:
    discovery = discovery_request(
        SimpleNamespace(review_instruction=None, resolution=None), "example.test",
        subject_term="subject", design_principles=PRINCIPLES, package_ids=[], cwd=ROOT,
    )
    return {
        **PROMPT_SECTIONS,
        "quickstart": QUICKSTART.read_text(encoding="utf-8"),
        "principles": (ROOT / "scripts/site_packages/knowledge/script-design-principles.md").read_text(encoding="utf-8"),
        "discovery": f"{discovery.system_prompt}\n\n{discovery.prompt}",
    }


def test_model_facing_api_references_resolve_and_module_topics_use_their_source_docs() -> None:
    topics = {
        topic for text in _model_texts().values()
        for topic in re.findall(r"--api\s+([a-z][a-z_]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*)", text)
    }
    assert {"site", "lifecycle", "db", "auth", "http"} <= topics
    for topic in topics:
        assert sdk_reference(topic)["interfaces"], topic
    for topic in ("site", "db", "archive", "auth", "http", "periodic", "current"):
        reference = sdk_reference(topic)
        assert reference["semantics"] == inspect.getdoc(getattr(sdk, topic))


def test_model_facing_texts_name_only_real_sdk_functions() -> None:
    for name, text in _model_texts().items():
        for module, function in _SDK_CALL.findall(text):
            assert hasattr(getattr(sdk, module), function), f"{name}: {module}.{function}"


def test_model_facing_texts_name_only_real_environment_variables(tmp_path: Path) -> None:
    capabilities = DirectAuthoringCapabilities(
        application_dsn="postgresql://localhost/authoring",
        artifact_packfile_root=tmp_path, approved_knowledge_root=tmp_path,
        source_read_paths=(tmp_path / "site-ai-authoring-quickstart.md",),
        proxy_tool_path=tmp_path / "proxy.py", candidate_tool_path=tmp_path / "candidate.py",
        evidence_tool_path=tmp_path / "evidence.py",
    )
    provided = set(capabilities.environment(tmp_path / "candidate", tmp_path / "evidence", package_id=9))
    for name, text in _model_texts().items():
        for variable in re.findall(r"\b(?:AICHIVER_[A-Z_]+|DATABASE_URL|PYTHONDONTWRITEBYTECODE)\b", text):
            assert variable in provided, f"{name}: {variable}"


def test_quickstart_python_blocks_compile_and_import_real_names() -> None:
    blocks = re.findall(r"```python\n(.*?)```", QUICKSTART.read_text(encoding="utf-8"), re.DOTALL)
    assert blocks
    for block in blocks:
        source = inspect.cleandoc("\n" + block)
        compile(source, "quickstart", "exec")
        for module, names in re.findall(r"^from (site_package_sdk(?:\.aio)?) import (.+)$", source, re.MULTILINE):
            owner = aio if module.endswith(".aio") else sdk
            for imported in names.split(","):
                assert hasattr(owner, imported.strip()), f"{module}.{imported.strip()}"
