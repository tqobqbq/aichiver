"""Select, generate, validate and publish exact package revisions with migagent."""

from __future__ import annotations

from typing import TYPE_CHECKING

from migagent import (
    Done,
    Fail,
    FlowContext,
    Next,
    PersistedStep,
    Wait,
    Workflow,
)

from aichiver.authoring.execution_policy import GENERATION_SCENES
from aichiver.authoring.feedback import SCRIPT_FAILURES, ValidationFeedback, validation_feedback
from aichiver.authoring.generation.prompts import PACKAGE_ZERO_CALL
from aichiver.authoring.generation.target_catalog import DISCOVERY_CALL
from aichiver.authoring.job_models import (
    CoordinationCommitOutcomeUnknown,
    GenerationRequest,
    PublicationOutcomeUnknown,
    RepeatedValidationFailure,
)
from aichiver.authoring.state import (
    STATE_CANCELLED,
    STATE_QUEUED,
    PackageWriterBusy,
    WorkflowConflict,
)
from aichiver.authoring.store import ApexBindingError
from aichiver.authoring.workflow_store import AUTHORING_WORKFLOW
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.packages.contract import check_site_notes
from aichiver.packages.contracts import PackageContractError, PackageDraining
from aichiver.packages.layout import package_lock

if TYPE_CHECKING:
    from aichiver.authoring.jobs import WorkflowService


def build_authoring_workflow(service: WorkflowService) -> Workflow:
    """Construct the declarative 4-step authoring workflow bound to ``service``."""

    def _job_and_runtime(ctx: FlowContext):
        job_id = int(ctx.data["job_id"])
        token = ctx.runtime["token"]
        deadline = ctx.runtime.get("deadline")
        cancellation = ctx.runtime["cancel_event"]
        job = service._read(lambda store: store.get_job(job_id))
        return job_id, job, token, deadline, cancellation

    def _repair(ctx, job, key: str | list[str], failure: ValidationFeedback) -> Fail | PersistedStep:
        record = failure.failure_key(key)
        if record in (job.validation_failures or ()):
            return _fail_repeated(job.job_id, RepeatedValidationFailure(failure))
        with service._step_transaction() as store:
            store.request_validation_repair(
                ctx.runtime["token"], feedback=failure.to_prompt(), failure=record,
            )
            return ctx.persist(Wait(next_step="generate", reason=str(failure)))

    def _fail_repeated(job_id: int, repeated: RepeatedValidationFailure) -> Fail:
        reason = f"同一候选重复出现相同的验证失败：{repeated.feedback}"[:2000]
        service.workspaces.mark_recovery(job_id)
        return Fail(reason, error_code="repeated_validation_failure")

    # ---------------------------- Step 1: Discovery ----------------------------
    def discovery_step(ctx: FlowContext):
        job_id, job, token, deadline, cancellation = _job_and_runtime(ctx)
        if job.state == STATE_QUEUED:
            job = service._write(lambda store: store.start_generation(token))
        pending_run_id = ctx.runtime.get("pending_run_id")
        decision = service._selections.get(job_id)
        if decision is None:
            extra = {"run_id": pending_run_id} if pending_run_id else {}
            decision = service.generator.select_target(
                job,
                deadline_monotonic=deadline,
                cancel_event=cancellation,
                **extra,
            )
            service._selections[job_id] = decision
        with service._step_transaction() as store:
            reason = decision.reason
            match decision.action:
                case "skip":
                    store.consume_llm(token)
                    reason = f"Discovery skipped: {reason}"
                    store.finish(job_id, state=STATE_CANCELLED, token=token, reason=reason)
                    transition = Done(status="cancelled", reason=reason)
                case "blacklist":
                    after = store.finish_blacklist(token, reason)
                    transition = Done(status="cancelled", reason=after.resolution)
                case "wait":
                    after = store.wait_for_apex(token, decision.apex_id, reason)
                    transition = Wait(next_step="discovery", reason=after.resolution or reason)
                case "create":
                    store.create_target(token, reason)
                    transition = Next("generate", reason=reason)
                case "reuse":
                    after = store.select_existing_target(token, decision.package_id, reason)
                    transition = (
                        Wait(next_step="discovery", reason=after.resolution or reason)
                        if after.state == STATE_QUEUED else Next("generate", reason=reason)
                    )
                case _:
                    raise WorkflowConflict("unknown discovery decision")
            result = ctx.persist(transition, output=decision)
        service._selections.pop(job_id, None)
        return result

    # ---------------------------- Step 2: Generate -----------------------------
    def generate_step(ctx: FlowContext):
        job_id, job, token, deadline, cancellation = _job_and_runtime(ctx)
        if job.state == STATE_QUEUED:
            job = service._write(lambda store: store.start_generation(token))
        service._hold_job_drain(job)
        job = service._write(lambda store: store.begin_update(token))
        package_id = job.target_package_id
        with service._package_guard(package_id), package_lock(package_id):
            base_commit = job.candidate_commit_oid or job.base_commit_oid
            released_source = service._source(package_id, job.base_commit_oid)
            source = released_source
            if job.candidate_commit_oid is not None:
                service.repository.retain_candidate(
                    job_id=job.job_id, claim_epoch=token.epoch, commit_oid=job.candidate_commit_oid
                )
                source = service._source(package_id, job.candidate_commit_oid)
            workspace = service.workspaces.prepare(job_id=job.job_id, source=source)
            service.workspaces.discard_other_claims(job.job_id, keep_claim_epoch=token.epoch)
            feedback = (
                None
                if job.validation_feedback is None
                else ValidationFeedback.from_prompt(job.validation_feedback)
            )
            feedback_key = None
            with service.generator.generation_conversation(job, cancel_event=cancellation):
                service._check_deadline(deadline)
                answer_base = (
                    service.repository.workspace_tree(
                        job_id=job.job_id,
                        claim_epoch=token.epoch,
                        base_commit=base_commit,
                        source=source,
                    )
                    if job.allow_answer
                    else None
                )
                submission = service.generator.generate(
                    GenerationRequest(
                        job=job,
                        workspace=workspace,
                        released_source=released_source,
                        validation_feedback=feedback,
                        deadline_monotonic=deadline,
                        discovery_reason=(
                            job.resolution.removeprefix("Discovery: ") if job.resolution else None
                        ),
                    )
                )
                if submission.action == "answer":
                    if answer_base is None:
                        raise WorkflowConflict("this execution does not permit a plain answer")
                    after = service.repository.workspace_tree(
                        job_id=job.job_id, claim_epoch=token.epoch, base_commit=base_commit,
                    )
                    if after != answer_base:
                        feedback_key = after
                        feedback = ValidationFeedback(
                            "SubmissionError",
                            "A plain answer changed package files. Submit the changes for validation and publication.",
                        )
                elif submission.action not in {"resume", "refuse"}:
                    try:
                        check_site_notes(workspace, package_id)
                        bindings = service._read(lambda store: store.apex_binding_plan(job, submission.bind_apexes))
                    except (PackageContractError, ApexBindingError) as exc:
                        feedback_key = list(submission.bind_apexes)
                        feedback = ValidationFeedback("SubmissionError", str(exc))
                    else:
                        committed = service.repository.commit_candidate(
                            job_id=job.job_id, claim_epoch=token.epoch, base_commit=base_commit,
                        )
                        run_id = service.generator.record_submission(committed, submission)

            # Wait for the process to exit before releasing the business writer.
            if feedback_key is not None:
                return _repair(ctx, job, feedback_key, feedback)
            if submission.action == "refuse":
                return Fail(f"模型拒绝生成：{submission.reason}")
            with service._step_transaction() as store:
                if submission.action == "resume":
                    store.resume_current(token, submission.reason)
                    return ctx.persist(Done(reason=submission.reason))
                if submission.action == "answer":
                    store.finish_answer(token, submission.reason)
                    return ctx.persist(Done(reason=submission.reason))
                store.mark_validating(token, committed, bindings)
                return ctx.persist(Next("validate", context_updates={
                    "candidate_commit_oid": committed, "authoring_run_id": run_id,
                }))

    # ---------------------------- Step 3: Validate -----------------------------
    def validate_step(ctx: FlowContext):
        job_id, job, token, deadline, cancellation = _job_and_runtime(ctx)
        service._hold_job_drain(job)
        package_id = job.target_package_id
        commit = job.candidate_commit_oid
        run_id = ctx.data.get("authoring_run_id")
        with service._package_guard(package_id), package_lock(package_id):
            snapshot = service.exports.materialize(package_id=package_id, commit_oid=commit)
            try:
                report = service.candidate_validator(
                    job, snapshot, deadline_monotonic=deadline, cancellation=cancellation
                )
            except SCRIPT_FAILURES as exc:
                feedback = validation_feedback(exc, snapshot.source)
                service.generator.record_validation(commit, feedback.to_prompt(), run_id=run_id)
                return _repair(ctx, job, commit, feedback)
            service.generator.record_validation(commit, report.as_dict(), run_id=run_id)
            with service._step_transaction() as store:
                store.mark_publishing(token, commit)
                return ctx.persist(Next("publish", context_updates={"candidate_commit_oid": commit}))

    def publish_step(ctx: FlowContext):
        job_id, job, token, deadline, _ = _job_and_runtime(ctx)
        result = service._publish(ctx, job, token, deadline)
        if isinstance(result, RepeatedValidationFailure):
            return _fail_repeated(job_id, result)
        return result

    wf = Workflow(
        AUTHORING_WORKFLOW, entry="discovery", failure_scope=service._failure_scope,
        passthrough=(PackageWriterBusy, PackageDraining, CoordinationCommitOutcomeUnknown,
                     PublicationOutcomeUnknown, CoordinatorLeadershipUnavailable),
    )
    wf.code_step(
        "discovery",
        discovery_step,
        calls=[DISCOVERY_CALL],
        transitions={"create / reuse": "generate", "wait / conflict": "discovery",
                     "blacklist / skip": Done(status="cancelled")},
        label="站点选择",
        description="为新主域名选择新建包、复用已有包、等待依赖、跳过或黑名单",
    )
    wf.code_step(
        "generate",
        generate_step,
        calls=[*(scene.value for scene in sorted(GENERATION_SCENES, key=lambda s: s.value)), PACKAGE_ZERO_CALL],
        transitions={"submit": "validate", "submission feedback": "generate",
                     "answer / resume": Done(), "refuse / repeated failure": Fail("")},
        label="代码生成 / 修复",
        description="在隔离工作区生成或修复站点包候选并提交 Git commit",
    )
    wf.code_step(
        "validate",
        validate_step,
        transitions={"validated": "publish", "repair": "generate", "repeated failure": Fail("")},
        label="生命周期验证",
        description="在可写快照内对精确候选 commit 执行结构检查与 prepare -> trial 验证",
    )
    wf.code_step(
        "publish",
        publish_step,
        transitions={"published": Done(), "activation repair": "generate", "repeated failure": Fail("")},
        label="原子发布",
        description="物化前端资产并在单一事务内运行 prepare 并切换线上版本",
    )
    return wf


__all__ = ["build_authoring_workflow"]
