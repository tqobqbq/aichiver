"""Prompt composition and live references; semantic ownership is reviewed in the sources."""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from migagent import AgentRequest

import site_package_sdk as sdk
from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.prompts import (
    PROMPT_SECTIONS,
    authoring_request,
    platform_schema_policy,
    terminal_policy,
)
from aichiver.authoring.generation.target_catalog import discovery_request
from aichiver.authoring.generation.terminal import (
    ControlEnvelope,
    RuntimeRepairEnvelope,
)
from aichiver.authoring.sdk_reference import sdk_reference
from site_package_sdk import aio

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
        if name not in {"validation_summary", "allow_resume", "allow_answer", "sections", "scene"}:
            context[name] = options.pop(name)
    return authoring_request(cwd=ROOT, **{
        "design_principles": PRINCIPLES, "task_context": context, **options,
    })


def test_generated_package_turns_layer_system_sections_and_stage_prompt() -> None:
    req = _prompts()
    sys_text = req.system_prompt or ""
    order = [
        sys_text.index(PROMPT_SECTIONS["clean_room"]),
        sys_text.index(PRINCIPLES),
        sys_text.index(platform_schema_policy()),
        sys_text.index(PROMPT_SECTIONS["tools"]),
        sys_text.index(PROMPT_SECTIONS["role"]),
        sys_text.index(PROMPT_SECTIONS["package"]),
    ]
    assert order == sorted(order)
    assert sys_text.count(PRINCIPLES) == 1
    assert PROMPT_SECTIONS["package_zero"] not in sys_text
    assert req.prompt.rsplit(_CONTEXT, 1)[1].startswith("{")
    assert PRINCIPLES not in req.prompt and PROMPT_SECTIONS["tools"] not in req.prompt
    for scene in ("validation_repair", "activation_repair", "runtime_diagnosis"):
        assert PROMPT_SECTIONS[scene] not in sys_text
        assert PROMPT_SECTIONS[scene] not in req.prompt


def test_authoring_and_repair_prompts_include_one_http_guide_and_the_full_help_command():
    guide = inspect.getdoc(sdk.http)
    for token in ("http.get(", "http.post(", "http.request(", "FetchedResponse", "HttpResult",
                  "3–15 s", "delay_seconds", "PG quota", "solver=None", "aisolver.Solver"):
        assert token in guide
    for turn in (
        _prompts(), _prompts(operation="reuse"),
        _prompts(operation="repair", allow_answer=True),
        _prompts(operation="repair", allow_resume=True),
        _prompts(operation="repair", validation_summary={"error": "trial failed"}),
        _prompts(operation="repair", scene="activation_repair", instruction="prepare failed"),
        _prompts(operation="repair", target_package_id=0, allow_resume=True),
    ):
        assert turn.system_prompt.count(guide) == 1
        assert 'python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL" --api http --detail' in turn.system_prompt
        assert guide not in turn.prompt


def test_history_tool_hint_follows_shared_prefix_only_for_released_package_work():
    release = {"current_commit_oid": "abc", "operation": "repair"}
    reuse = _prompts(operation="reuse", current_commit_oid="abc")
    create = _prompts()
    assert create.system_prompt == reuse.system_prompt
    assert reuse.prompt.startswith(create.prompt.partition(_CONTEXT)[0])
    for turn in (reuse, _prompts(**release, allow_resume=True), _prompts(**release)):
        assert "changes --help" not in turn.system_prompt
        prefix, context = turn.prompt.split(_CONTEXT)
        assert "changes --help" in prefix and json.loads(context)["current_commit_oid"] == "abc"
    for turn in (
        create, _prompts(operation="reuse"), _prompts(**release, target_package_id=0),
        _prompts(**release, validation_summary={"error": "trial failed"}),
        _prompts(**release, instruction="activation", scene="activation_repair"),
        _prompts(**release, instruction="question", allow_answer=True),
    ):
        assert "changes --help" not in turn.system_prompt + turn.prompt
    assert "changes --help" not in QUICKSTART.read_text()


def test_cross_scene_system_prompts_share_maximal_prefix_for_caching() -> None:

    real_principles = (ROOT / "scripts/site_packages/knowledge/script-design-principles.md").read_text(encoding="utf-8")
    discovery = discovery_request(
        SimpleNamespace(apex_domain_id=7, instruction=None, resolution=None),
        "example.test",
        subject_term="subject",
        design_principles=real_principles,
        package_ids=[],
        cwd=ROOT,
    )
    p0 = authoring_request(
        cwd=ROOT, design_principles=real_principles,
        task_context={"apex_domain": "example.test", "apex_domain_id": 7, "target_package_id": 0, "operation": "repair"},
        allow_resume=True,
    )
    create = authoring_request(
        cwd=ROOT, design_principles=real_principles,
        task_context={"apex_domain": "example.test", "apex_domain_id": 7, "target_package_id": 9, "operation": "create"},
    )
    repair = authoring_request(
        cwd=ROOT, design_principles=real_principles,
        task_context={"apex_domain": "example.test", "apex_domain_id": 7, "target_package_id": 9, "operation": "repair"},
        allow_resume=True,
    )
    sys_discovery = discovery.system_prompt or ""
    assert "changes --help" not in sys_discovery + discovery.prompt
    sys_p0 = p0.system_prompt or ""
    sys_create = create.system_prompt or ""
    sys_repair = repair.system_prompt or ""

    # Level 0: ALL scenes start with CLEAN_ROOM + Principles Intro/Section 1.
    sec1_cut = real_principles.index("\n## 2.")
    level0 = (
        f"{PROMPT_SECTIONS['clean_room']}\n\n"
        f"SCRIPT DESIGN PRINCIPLES (operator-maintained, authoritative):\n{real_principles[:sec1_cut].rstrip()}"
    )
    for text in (sys_discovery, sys_p0, sys_create, sys_repair):
        assert text.startswith(level0)

    # Level 1: Review + Package 0 + Create + Repair share CLEAN_ROOM + FULL PRINCIPLES + PLATFORM_SCHEMA.
    level1 = (
        f"{PROMPT_SECTIONS['clean_room']}\n\n"
        f"SCRIPT DESIGN PRINCIPLES (operator-maintained, authoritative):\n{real_principles.rstrip()}\n\n"
        f"{platform_schema_policy()}"
    )
    for text in (sys_p0, sys_create, sys_repair):
        assert text.startswith(level1)

    # Level 2: Package 0 + Create + Repair additionally share TOOLS.
    level2 = f"{level1}\n\n{PROMPT_SECTIONS['tools']}"
    for text in (sys_p0, sys_create, sys_repair):
        assert text.startswith(level2)

    # Level 3: Create + Repair additionally share ROLE, diverging only at the final package section.
    level3 = f"{level2}\n\n{PROMPT_SECTIONS['role']}"
    assert sys_create.startswith(level3) and sys_repair.startswith(level3)

    # Inside TOOLS, candidate_tool comes after evidence_tool and proxy_tool.
    tools = PROMPT_SECTIONS["tools"]
    assert tools.index("AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL") < tools.index("AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL")
    assert tools.index("AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL") < tools.index("AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL")


@pytest.mark.parametrize(("options", "scene"), [
    ({"validation_summary": {"type": "ValueError", "message": "m"}}, "validation_repair"),
    ({"instruction": "prepare() failed on production", "scene": "activation_repair"}, "activation_repair"),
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
    req = _prompts(operation=operation)
    assert ("bind_apexes is always empty" in req.prompt) is not binds
    if operation == "repair":
        assert PROMPT_SECTIONS["package_repair"] in (req.system_prompt or "")
        assert PROMPT_SECTIONS["package"] not in (req.system_prompt or "")
    else:
        assert PROMPT_SECTIONS["package"] in (req.system_prompt or "")
        assert PROMPT_SECTIONS["package_repair"] not in (req.system_prompt or "")


def test_repair_turns_share_identical_system_prompt_for_session_resumption() -> None:
    diagnosis = _prompts(operation="repair", runtime_error={"type": "KeyError"}, allow_resume=True)
    validation = _prompts(operation="repair", validation_summary={"type": "ValueError", "message": "m"})
    review = _prompts(operation="repair", instruction="Keep existing parser.")
    assert diagnosis.system_prompt == validation.system_prompt == review.system_prompt
    assert PROMPT_SECTIONS["package_repair"] in (diagnosis.system_prompt or "")
    assert "--init-ui" not in (diagnosis.system_prompt or "")
    assert "bind_apexes" not in (diagnosis.system_prompt or "")


def test_package_zero_repair_keeps_its_shared_scope() -> None:
    req = _prompts(target_package_id=0, operation="repair", runtime_error={"type": "RuntimeFailureBatch"},
                   allow_resume=True)
    assert req.system_prompt is not None
    assert req.system_prompt.startswith(PROMPT_SECTIONS["clean_room"])
    assert req.system_prompt.endswith(PROMPT_SECTIONS["package_zero"])
    for generic in ("role", "package", "package_repair"):
        assert PROMPT_SECTIONS[generic] not in req.system_prompt
    assert "bind_apexes is always empty" in req.prompt
    assert req.system_prompt.count(PRINCIPLES) == 1
    assert req.prompt.startswith(PROMPT_SECTIONS["runtime_diagnosis"])


def test_target_context_is_the_untrusted_json_tail() -> None:
    full = _prompts(instruction='repair the "parser"\n保留内容', discovery_reason="media host").prompt
    payload = json.loads(full.rsplit(_CONTEXT, 1)[1])
    assert payload == {
        "apex_domain": "example.test", "apex_domain_id": 7, "target_package_id": 9, "operation": "create",
        "instruction": 'repair the "parser"\n保留内容', "discovery_reason": "media host",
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
        SimpleNamespace(instruction=None, resolution=None), "example.test",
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
    discovery_provided = set(capabilities.environment())
    for name, text in _model_texts().items():
        allowed = discovery_provided if name == "discovery" else provided
        for variable in re.findall(r"\b(?:AICHIVER_[A-Z_]+|DATABASE_URL|PYTHONDONTWRITEBYTECODE)\b", text):
            assert variable in allowed, f"{name}: {variable}"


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
