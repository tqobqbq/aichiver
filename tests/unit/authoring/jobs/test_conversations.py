from __future__ import annotations

import pytest
from migagent import RunMetrics
from sqlalchemy import select

from aichiver.authoring.generation.terminal import ConversationEnvelope
from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import PackageWriterBusy, WorkflowConflict
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import LlmConversation, LlmConversationMessage, SiteAiPackage
from aichiver.packages.console.service import SiteAiConsoleService


def _start(env, instruction="解释当前分页逻辑"):
    with env.sessions() as db:
        job = AuthoringJobRepository(db).begin_repair(
            None, 1, instruction=instruction, conversation_mode="new",
        )
        db.commit()
        return job


def _answer(env):
    def generate(request):
        # The host drains before starting the agent, even for a plain answer.
        assert request.job.target_package_id in env.runtime.blocked
        assert request.job.allow_answer
        return ConversationEnvelope(action="answer", reason="当前脚本按下一页链接遍历。", bind_apexes=[])
    return generate


def test_plain_answer_releases_execution_and_can_continue_same_conversation(workflow):
    env = workflow
    job = _start(env)
    env.generator.generate = _answer(env)
    env.service.run_once(job.job_id)
    assert env.job(job.job_id).state == "succeeded"
    assert not env.runtime.blocked
    assert not env.runtime.validations
    assert not env.runtime.prepares
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 1).current_commit_oid == env.initial
        assert db.get(LlmConversation, job.conversation_id).title == "解释当前分页逻辑"
        next_job = AuthoringJobRepository(db).continue_conversation(
            job.conversation_id, instruction="说明它的边界情况", expected_job_id=job.job_id,
        )
        db.commit()
        assert next_job.job_id != job.job_id
        assert next_job.conversation_id == job.conversation_id
        assert next_job.conversation_mode == "resume"
        assert next_job.allow_answer
        assert next_job.base_commit_oid == env.initial
        assert list(db.scalars(select(LlmConversationMessage.content).order_by(LlmConversationMessage.id))) == [
            "解释当前分页逻辑", "说明它的边界情况",
        ]


def test_busy_package_does_not_accept_a_new_chat_or_queue_messages(workflow):
    env = workflow
    job = _start(env)
    with env.sessions() as db:
        store = AuthoringJobRepository(db)
        with pytest.raises(PackageWriterBusy):
            store.begin_repair(None, 1, instruction="另一个请求", conversation_mode="new")
        with pytest.raises(WorkflowConflict, match="not finished"):
            store.continue_conversation(job.conversation_id, instruction="抢先发送", expected_job_id=job.job_id)
        assert len(list(db.scalars(select(LlmConversation)))) == 1
        assert len(list(db.scalars(select(LlmConversationMessage)))) == 1


def test_plain_answer_uses_deployment_source_for_unpublished_package_zero(workflow):
    env = workflow
    with env.sessions() as db:
        job = AuthoringJobRepository(db).begin_repair(
            None, 0, instruction="解释默认脚本", conversation_mode="new",
        )
        db.commit()
    env.generator.generate = _answer(env)
    env.service.run_once(job.job_id)
    assert env.job(job.job_id).state == "succeeded"
    assert not env.runtime.blocked
    assert not env.runtime.validations
    with env.sessions() as db:
        assert db.get(SiteAiPackage, 0).current_commit_oid is None


def test_stale_tab_cannot_start_another_execution(workflow):
    env = workflow
    job = _start(env)
    env.generator.generate = _answer(env)
    env.service.run_once(job.job_id)
    with env.sessions() as db:
        store = AuthoringJobRepository(db)
        store.continue_conversation(job.conversation_id, instruction="第一条", expected_job_id=job.job_id)
        db.commit()
    with env.sessions() as db:
        with pytest.raises(WorkflowConflict, match="conversation changed"):
            AuthoringJobRepository(db).continue_conversation(
                job.conversation_id, instruction="重复发送", expected_job_id=job.job_id,
            )
        assert len(list(db.scalars(select(LlmConversationMessage)))) == 2


def test_answer_about_pending_candidate_preserves_review_and_drain(workflow):
    env = workflow
    job = _start(env, "修复分页")
    env.service.run_once(job.job_id)
    candidate = env.job(job.job_id)
    assert candidate.state == "awaiting_review"
    env.service.modify(
        job.job_id, instruction="解释这次修改", conversational=True,
        expected_commit_oid=candidate.candidate_commit_oid, expected_review_epoch=candidate.claim_epoch,
    )
    env.generator.generate = _answer(env)
    env.service.run_once(job.job_id)
    explained = env.job(job.job_id)
    assert explained.state == "awaiting_review"
    assert explained.candidate_commit_oid == candidate.candidate_commit_oid
    assert explained.manual_review_required
    assert 1 in env.runtime.blocked
    assert not env.runtime.prepares
    env.service.accept(
        job.job_id, expected_commit_oid=explained.candidate_commit_oid,
        expected_review_epoch=explained.claim_epoch,
    )
    env.service.run_once(job.job_id)
    assert env.job(job.job_id).state == "succeeded"
    assert not env.runtime.blocked


def test_answer_with_source_edits_must_submit_and_validate_them(workflow):
    env = workflow
    job = _start(env)
    original = env.generator.generate
    requests = []

    def generate(request):
        requests.append(request)
        if len(requests) == 1:
            (request.workspace / "changed.py").write_text("value = 42\n")
            return ConversationEnvelope(action="answer", reason="顺便修改了文件。", bind_apexes=[])
        assert not request.job.allow_answer
        assert "plain answer changed package files" in str(request.validation_feedback)
        assert (request.workspace / "changed.py").read_text() == "value = 42\n"
        return original(request)

    env.generator.generate = generate
    env.service.run_once(job.job_id)
    result = env.job(job.job_id)
    assert result.state == "awaiting_review"
    assert len(requests) == 2
    assert len(env.runtime.validations) == 1
    exported = env.service.exports.materialize(package_id=1, commit_oid=result.candidate_commit_oid)
    assert (exported.source / "changed.py").read_text() == "value = 42\n"


def test_publication_keeps_the_original_diff_available(workflow):
    env = workflow
    job = _start(env, "修复分页")
    env.service.run_once(job.job_id)
    pending = env.job(job.job_id)
    env.service.accept(job.job_id, expected_commit_oid=pending.candidate_commit_oid,
                       expected_review_epoch=pending.claim_epoch)
    env.service.run_once(job.job_id)
    console = SiteAiConsoleService(layout=env.workspaces.layout, exports=env.service.exports, workflow=env.service)
    with env.sessions() as db:
        diff = console.candidate_diff(db, job_id=job.job_id, expected_commit_oid=pending.candidate_commit_oid,
                                      offset=0, limit=65536)
    assert diff["base_commit_oid"] == env.initial
    assert "+revision = 1" in diff["content"]


def test_resumed_answer_cannot_discard_edits_from_an_interrupted_turn(workflow):
    env = workflow
    job = _start(env)
    original = env.generator.generate

    def interrupted(request):
        (request.workspace / "unfinished.py").write_text("value = 42\n")
        raise LLMError("temporary provider outage", metrics=RunMetrics(
            adapter="codex", model="test", effort="low", elapsed_seconds=1,
            failure_category="provider_unavailable",
        ))

    env.generator.generate = interrupted
    with pytest.raises(LLMError):
        env.service.run_once(job.job_id)
    assert env.workspaces.recovery_available(job.job_id)
    env.service.resume_failed(job.job_id)

    def resumed(request):
        if request.validation_feedback is None:
            return ConversationEnvelope(action="answer", reason="这里是解释。", bind_apexes=[])
        assert (request.workspace / "unfinished.py").read_text() == "value = 42\n"
        return original(request)

    env.generator.generate = resumed
    env.service.run_once(job.job_id)
    result = env.job(job.job_id)
    assert result.state == "awaiting_review"
    exported = env.service.exports.materialize(package_id=1, commit_oid=result.candidate_commit_oid)
    assert (exported.source / "unfinished.py").read_text() == "value = 42\n"


def test_rejected_candidate_remains_reachable_for_conversation_history(workflow):
    env = workflow
    job = _start(env, "修复分页")
    env.service.run_once(job.job_id)
    pending = env.job(job.job_id)
    env.service.reject(job.job_id, expected_commit_oid=pending.candidate_commit_oid,
                       expected_review_epoch=pending.claim_epoch)
    assert pending.candidate_commit_oid in {commit for _, commit in env.repository.revision_refs(1)}
    assert not env.repository.job_claim_refs(job.job_id)
