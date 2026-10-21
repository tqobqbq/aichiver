from __future__ import annotations

import json
import shutil
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.prompts import PROMPT_SECTIONS
from aichiver.authoring.llm import LLMConfig, LLMResult, TurnMetrics
from aichiver.authoring.execution_policy import default_execution_policy, Scene
from aichiver.authoring.global_notes import GlobalNotesError
from local_experiments.site_ai.round_inputs import freeze_round_inputs
from local_experiments.site_ai.notes import frozen_notes_turn


_SECTIONS = {
    **PROMPT_SECTIONS, "role": "First authoring prompt", "validation_repair": "First repair prompt",
}


def _inputs(tmp_path: Path):
    repo = tmp_path / "repo"
    source = repo / "src"
    source.mkdir(parents=True)
    source.joinpath("example.py").write_text("frozen source\n")
    scripts = repo / "scripts"
    scripts.mkdir()
    for name in ("proxy", "candidate", "evidence"):
        scripts.joinpath(f"{name}.py").write_text(f"{name} tool\n")
    knowledge = scripts / "site_packages" / "knowledge"
    knowledge.mkdir(parents=True)
    knowledge.joinpath("global-notes.md").write_text("Frozen notes\r\n", newline="")
    knowledge.joinpath("script-design-principles.md").write_text("Frozen design principles\n")
    baseline = tmp_path / "baseline"
    shutil.copytree(repo, baseline)
    packfiles = tmp_path / "data" / "packfiles"
    packfiles.mkdir(parents=True)
    packfiles.joinpath("1.pack").write_bytes(b"initial capture")
    capabilities = DirectAuthoringCapabilities(
        application_dsn="postgresql://localhost/round",
        artifact_packfile_root=packfiles,
        approved_knowledge_root=knowledge,
        source_read_paths=(source,),
        proxy_tool_path=scripts / "proxy.py",
        candidate_tool_path=scripts / "candidate.py",
        evidence_tool_path=scripts / "evidence.py",
    )
    deployment = {"model": "first-model", "effort": "high"}
    service = SimpleNamespace(
        llm_config=LLMConfig("codex", **deployment),
        _turn_timeout_seconds=30,
        executor=SimpleNamespace(policy=lambda: default_execution_policy(LLMConfig("codex", **deployment), 30)),
        direct_capabilities=capabilities,
        prompt_sections=_SECTIONS,
        discovery_prompt=lambda *args, **kwargs: "First discovery prompt",
    )
    return repo, baseline, service, deployment


def test_freeze_preserves_saved_scene_settings_and_profiles(tmp_path):
    repo, baseline, service, _ = _inputs(tmp_path)
    policy = service.executor.policy()
    policy.scenes[Scene.INITIAL_GENERATION].session_mode = "resume"
    policy.scenes[Scene.VALIDATION_REPAIR].review_mode = "none"
    policy.profiles[0].extra_args = ["--full-auto"]
    service.executor.policy = lambda: policy
    frozen = freeze_round_inputs(service, repo_root=repo, source_baseline=baseline,
                                 inputs_root=tmp_path / "inputs", initial_data={})
    assert frozen.execution_policy == policy
    policy.scenes[Scene.VALIDATION_REPAIR].review_mode = "manual"
    assert service.executor.policy().scenes[Scene.VALIDATION_REPAIR].review_mode == "none"


def test_round_uses_frozen_configuration_sources_tools_and_notes(tmp_path: Path) -> None:
    repo, baseline, service, deployment = _inputs(tmp_path)
    data = {"captures": [{"capture_id": 1}], "topic": "subject"}
    live_capabilities = service.direct_capabilities
    frozen = freeze_round_inputs(
        service, repo_root=repo, source_baseline=baseline,
        inputs_root=tmp_path / "inputs", initial_data=data,
    )
    deployment.update(model="second-model", effort="low")
    repo.joinpath("src", "example.py").write_text("changed source\n")
    repo.joinpath("scripts", "proxy.py").write_text("changed tool\n")
    live_capabilities.approved_knowledge_root.joinpath("global-notes.md").write_text(
        "Next round notes\n",
    )
    live_capabilities.artifact_packfile_root.joinpath("1.pack").write_bytes(b"new capture")
    data["captures"][0]["capture_id"] = 2

    assert service.llm_config == LLMConfig("codex", "first-model", "high")
    assert service.prompt_sections == _SECTIONS
    assert service.discovery_prompt() == "First discovery prompt"
    capabilities = service.direct_capabilities
    assert all(frozen.source_root in path.parents for path in capabilities.source_read_paths)
    assert capabilities.proxy_tool_path.read_text() == "proxy tool\n"
    assert frozen.source_root.joinpath("src", "example.py").read_text() == "frozen source\n"
    assert json.loads(frozen.initial_data_json)["captures"] == [{"capture_id": 1}]
    assert frozen.initial_data_root.joinpath("packfiles", "1.pack").read_bytes() == b"initial capture"
    assert frozen.notes_baseline == "Frozen notes\r\n"
    assert not frozen.source_root.joinpath("src", "example.py").stat().st_mode & 0o222

    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    with service.notes_turn(workspace, job_id=1, turn_id="authoring"):
        assert workspace.joinpath("GLOBAL_NOTES.md").read_bytes() == b"Frozen notes\r\n"
        workspace.joinpath("GLOBAL_NOTES.md").write_text("Round-local improvement\n")
    with service.notes_turn(workspace, job_id=1, turn_id="repair"):
        assert workspace.joinpath("GLOBAL_NOTES.md").read_text() == "Round-local improvement\n"
        assert service.llm_config is frozen.llm
    assert live_capabilities.approved_knowledge_root.joinpath("global-notes.md").read_text() == "Next round notes\n"


def test_round_rejects_source_links_to_mutable_external_files(tmp_path: Path) -> None:
    repo, baseline, service, _deployment = _inputs(tmp_path)
    baseline.joinpath("src", "link.py").symlink_to(repo / "src" / "example.py")

    with pytest.raises(ValueError, match="plain files"):
        freeze_round_inputs(
            service, repo_root=repo, source_baseline=baseline,
            inputs_root=tmp_path / "inputs", initial_data={},
        )


def test_round_uses_the_prepared_packfiles_after_live_capture_data_changes(tmp_path: Path) -> None:
    repo, baseline, service, _deployment = _inputs(tmp_path)
    prepared = tmp_path / "prepared-packfiles"
    shutil.copytree(service.direct_capabilities.artifact_packfile_root, prepared)
    service.direct_capabilities.artifact_packfile_root.joinpath("1.pack").write_bytes(b"later capture")

    frozen = freeze_round_inputs(
        service, repo_root=repo, source_baseline=baseline,
        inputs_root=tmp_path / "inputs", initial_data={}, initial_packfile_root=prepared,
    )

    assert frozen.initial_data_root.joinpath("packfiles", "1.pack").read_bytes() == b"initial capture"
    assert service.direct_capabilities.artifact_packfile_root.joinpath("1.pack").read_bytes() == b"later capture"


def test_restart_reuses_frozen_inputs_and_round_local_notes(tmp_path: Path) -> None:
    repo, baseline, service, _deployment = _inputs(tmp_path)
    original_capabilities = service.direct_capabilities
    options = dict(
        repo_root=repo, source_baseline=baseline, inputs_root=tmp_path / "inputs",
        initial_data={"captures": [1]}, notes_draft_root=tmp_path / "notes",
    )
    first = freeze_round_inputs(service, **options)
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    with service.notes_turn(workspace, job_id=1, turn_id="authoring"):
        workspace.joinpath("GLOBAL_NOTES.md").write_text("Same-round draft\n")
    before = {
        str(path.relative_to(first.source_root.parent)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in first.source_root.parent.rglob("*") if path.is_file()
    }
    baseline.joinpath("src", "example.py").write_text("Next-round implementation\n")
    original_capabilities.approved_knowledge_root.joinpath("global-notes.md").write_text("Next-round notes\n")
    original_capabilities.artifact_packfile_root.joinpath("1.pack").write_bytes(b"newer capture")
    service.direct_capabilities = replace(
        original_capabilities,
        proxy_pool_json='{"routes":[{"name":"capture","url":"http://relay:4567"}]}',
    )
    resumed = freeze_round_inputs(service, **options, reuse_existing=True)
    after = {
        str(path.relative_to(resumed.source_root.parent)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in resumed.source_root.parent.rglob("*") if path.is_file()
    }
    assert before == after
    assert resumed.notes_baseline == "Frozen notes\r\n"
    assert (tmp_path / "notes" / "global-notes.md").read_text() == "Same-round draft\n"
    assert "relay:4567" in service.direct_capabilities.proxy_pool_json
    with service.notes_turn(workspace, job_id=1, turn_id="repair"):
        assert workspace.joinpath("GLOBAL_NOTES.md").read_text() == "Same-round draft\n"
        workspace.joinpath("GLOBAL_NOTES.md").write_text("Same-round revised draft\n")
    restored_workspace = tmp_path / "restored-candidate"
    restored_workspace.mkdir()
    with service.notes_turn(restored_workspace, job_id=1, turn_id="repair"):
        assert restored_workspace.joinpath("GLOBAL_NOTES.md").read_text() == "Same-round revised draft\n"


def test_explicit_same_round_runtime_revision_preserves_working_notes(tmp_path: Path) -> None:
    repo, baseline, service, _deployment = _inputs(tmp_path)
    notes = tmp_path / "notes"
    notes.mkdir()
    notes.joinpath("global-notes.md").write_text("Same-round draft\n")
    approved = baseline.joinpath("scripts", "site_packages", "knowledge", "global-notes.md").read_bytes()
    frozen = freeze_round_inputs(
        service, repo_root=repo, source_baseline=baseline,
        inputs_root=tmp_path / "runtime-revision-inputs", initial_data={},
        notes_draft_root=notes, resume_notes=True,
    )
    workspace = tmp_path / "repair-candidate"
    workspace.mkdir()
    with service.notes_turn(workspace, job_id=2, turn_id="repair"):
        assert workspace.joinpath("GLOBAL_NOTES.md").read_text() == "Same-round draft\n"
    assert frozen.source_root.joinpath("scripts", "site_packages", "knowledge", "global-notes.md").read_bytes() == approved


@pytest.mark.parametrize("changed", ["model", "prompt", "initial_data"])
def test_restart_rejects_mismatched_round(tmp_path: Path, changed: str) -> None:
    repo, baseline, service, _deployment = _inputs(tmp_path)
    capabilities = service.direct_capabilities
    options = dict(
        repo_root=repo, source_baseline=baseline, inputs_root=tmp_path / "inputs",
        initial_data={"captures": [1]},
    )
    freeze_round_inputs(service, **options)
    service.direct_capabilities = capabilities
    if changed == "model":
        service.llm_config = LLMConfig("codex", "different-model", "high")
    elif changed == "prompt":
        service.prompt_sections = {"role": "Changed prompt"}
    else:
        options["initial_data"] = {"captures": [2]}
    with pytest.raises(ValueError, match="do not match"):
        freeze_round_inputs(service, **options, reuse_existing=True)


def test_experiment_notes_cannot_overwrite_a_link_target(tmp_path: Path) -> None:
    repo, baseline, service, _deployment = _inputs(tmp_path)
    freeze_round_inputs(
        service, repo_root=repo, source_baseline=baseline,
        inputs_root=tmp_path / "inputs", initial_data={},
    )
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    target = tmp_path / "unrelated.md"
    target.write_text("Keep this file\n")
    workspace.joinpath("GLOBAL_NOTES.md").symlink_to(target)

    with pytest.raises(GlobalNotesError, match="regular"):
        with service.notes_turn(workspace, job_id=1, turn_id="first"):
            pytest.fail("invalid notes must fail before invoking the model")

    assert target.read_text() == "Keep this file\n"


def test_failed_turn_preserves_candidate_before_workspace_cleanup(tmp_path: Path) -> None:
    approved = tmp_path / "approved"
    approved.mkdir()
    approved.joinpath("global-notes.md").write_text("Approved lesson\n")
    draft_root = tmp_path / "round" / "notes"
    turn = frozen_notes_turn(approved, draft_root=draft_root)
    workspace = tmp_path / "candidate"
    workspace.mkdir()

    with pytest.raises(TimeoutError, match="turn ended"):
        with turn(workspace, job_id=1, turn_id="authoring"):
            workspace.joinpath("GLOBAL_NOTES.md").write_text("Unreviewed lesson\n")
            workspace.joinpath("router.py").write_text("def select(): pass\n")
            workspace.joinpath(".git").mkdir()
            workspace.joinpath(".git", "config").write_text("private git metadata")
            workspace.joinpath("__pycache__").mkdir()
            raise TimeoutError("turn ended")
    shutil.rmtree(workspace)

    [snapshot] = (draft_root.parent / "turn-candidates").iterdir()
    assert snapshot.joinpath("router.py").read_text() == "def select(): pass\n"
    assert snapshot.joinpath("GLOBAL_NOTES.md").read_text() == "Unreviewed lesson\n"
    assert not snapshot.joinpath(".git").exists()
    assert not snapshot.joinpath("__pycache__").exists()
    assert approved.joinpath("global-notes.md").read_text() == "Approved lesson\n"


def test_evidence_copy_failure_keeps_original_turn_error(tmp_path: Path, monkeypatch) -> None:
    approved = tmp_path / "approved"
    approved.mkdir()
    approved.joinpath("global-notes.md").write_text("Approved lesson\n")
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    draft_root = tmp_path / "round" / "notes"
    turn = frozen_notes_turn(approved, draft_root=draft_root)
    monkeypatch.setattr(shutil, "copytree", Mock(side_effect=OSError("disk unavailable")))

    with pytest.raises(TimeoutError, match="turn ended") as caught:
        with turn(workspace, job_id=1, turn_id="authoring"):
            workspace.joinpath("GLOBAL_NOTES.md").write_text("Unreviewed lesson\n")
            raise TimeoutError("turn ended")

    assert "disk unavailable" in caught.value.__notes__[0]
    assert draft_root.joinpath("global-notes.md").read_text() == "Unreviewed lesson\n"


def test_service_discovery_authoring_and_repair_share_frozen_round_inputs(
    tmp_path: Path,
) -> None:
    from aichiver.authoring.service import AuthoringService
    from aichiver.authoring.feedback import ValidationFeedback
    from aichiver.authoring.job_models import (
        Submission,
        GenerationRequest,
        TargetKind,
    )
    from aichiver.authoring.state import (
        JobSnapshot,
        OP_CREATE,
        OP_SELECT,
        STATE_GENERATING,
    )
    from local_experiments.site_ai.pixiv.run_round import (
        _copy_agent_audit,
        _provider_event_summary,
    )

    repo, baseline, setup, deployment = _inputs(tmp_path)
    database = Mock()
    database.get.return_value = SimpleNamespace(id=1, apex_hostname="example.test")
    database.execute.return_value = MagicMock()
    database.execute.return_value.all.return_value = []
    database.execute.return_value.__iter__.return_value = iter(())
    calls: list[dict[str, object]] = []
    adapters = []

    class Adapter:
        def __init__(self, context):
            self.context = context

        def run(self, request):
            turn = {"workspace": request.workspace, "prompt": request.prompt, "continuation": request.continuation,
                    "model": request.config.model, "effort": request.config.effort,
                    "phase": "discovery" if "blacklist" in request.schema["properties"]["action"]["enum"] else "authoring"}
            access = self.context
            sources = json.loads(access.environment["AICHIVER_SOURCE_PATHS_JSON"])
            notes = Path(access.environment["AICHIVER_APPROVED_KNOWLEDGE_ROOT"])
            calls.append({
                **turn,
                "source": Path(sources[0]).joinpath("example.py").read_text(),
                "baseline": notes.joinpath("global-notes.md").read_bytes(),
                "tool": Path(access.environment["AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL"]).read_text(),
            })
            if turn["phase"] == "discovery":
                value = {"action": "create", "package_id": None, "apex_id": None, "reason": "create"}
                continuation = "discovery-session"
            else:
                path = turn["workspace"] / "GLOBAL_NOTES.md"
                calls[-1]["draft"] = path.read_text()
                path.write_text("Round-local improvement\n")
                value = {"action": "submit", "reason": "ready", "bind_apexes": []}
                continuation = "authoring-session"
            return LLMResult(
                value=value, continuation=continuation,
                metrics=TurnMetrics(
                    adapter="codex", model=turn["model"], effort=turn["effort"],
                    elapsed_seconds=0.01, model_invoked=True,
                ),
            )

    def adapter_factory(name, context):
        assert name == "codex"
        adapter = Adapter(context)
        adapters.append(adapter)
        return adapter

    service = AuthoringService(
        session_scope=lambda: nullcontext(database),
        exports=Mock(),
        selection_root=tmp_path / "selection",
        run_root=tmp_path / "runs",
        authoring_cgroup_root=tmp_path / "cgroup",
        direct_capabilities=setup.direct_capabilities,
        authoring_subject="subject",
        llm_config=setup.llm_config,
        turn_timeout_seconds=30,
        adapter_factory=adapter_factory,
        prompt_sections=setup.prompt_sections,
        discovery_prompt=setup.discovery_prompt,
    )
    freeze_round_inputs(
        service, repo_root=repo, source_baseline=baseline,
        inputs_root=tmp_path / "inputs", initial_data={"captures": [1]},
    )
    selection = JobSnapshot(
        job_id=1, apex_domain_id=1, target_package_id=None,
        operation=OP_SELECT, state=STATE_GENERATING,
        review_instruction=None, candidate_commit_oid=None,
        claim_epoch=1,
    )
    try:
        assert service.select_target(selection).kind is TargetKind.CREATE
        deployment.update(model="new-model", effort="low")
        repo.joinpath("src", "example.py").write_text("Changed checkout source\n")
        setup.direct_capabilities.approved_knowledge_root.joinpath("global-notes.md").write_text(
            "New shared baseline\n",
        )
        candidate = tmp_path / "candidate"
        candidate.mkdir()
        authoring = replace(selection, operation=OP_CREATE, target_package_id=2)
        request = GenerationRequest(
            job=authoring, workspace=candidate, validation_feedback=None,
            deadline_monotonic=None,
        )
        with service.generation_conversation(authoring):
            assert service.generate(request) == Submission()
            deployment.update(model="another-model", effort="medium")
            assert service.generate(replace(
                request, validation_feedback=ValidationFeedback("RuntimeError", "validation failed"),
            )) == Submission()
    finally:
        service.close()

    assert [call["phase"] for call in calls] == ["discovery", "authoring", "authoring"]
    assert {(call["model"], call["effort"]) for call in calls} == {("first-model", "high")}
    assert {call["source"] for call in calls} == {"frozen source\n"}
    assert {call["baseline"] for call in calls} == {b"Frozen notes\r\n"}
    assert {call["tool"] for call in calls} == {"evidence tool\n"}
    assert calls[0]["prompt"] == "First discovery prompt"
    assert "First authoring prompt" in calls[1]["prompt"]
    assert "First repair prompt" in calls[2]["prompt"]
    assert calls[1]["draft"] == "Frozen notes\n"
    assert calls[2]["draft"] == "Round-local improvement\n"
    assert calls[1]["continuation"] is None
    assert calls[2]["continuation"] == "authoring-session"
    assert not service._open_sessions
    assert not service.pending_global_notes_reviews
    assert setup.direct_capabilities.approved_knowledge_root.joinpath("global-notes.md").read_text() == "New shared baseline\n"
    audit_root = tmp_path / "controller-evidence"
    assert len(_copy_agent_audit(tmp_path / "runs", audit_root)) == 2
    assert len(list(audit_root.rglob("prompt-*.md"))) == 3
    assert len(list(audit_root.rglob("result.json"))) == 2
    requests = [json.loads(path.read_text()) for path in audit_root.rglob("request-*.json")]
    assert sorted(request["prompt"] for request in requests) == sorted(call["prompt"] for call in calls)
    assert _provider_event_summary(audit_root)["event_type_counts"] == {
        "turn_completed": 3, "llm_profile_started": 3, "llm_request_prepared": 3,
    }
