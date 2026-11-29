"""Declarative migagent.Workflow graph for aichiver's full authoring lifecycle.

Chains ``discovery -> generate -> validate -> review -> publish`` with bounded
revision loops, conditional branching via ``route_by`` / ``loop_to``, durable
``Wait`` pauses for external dependencies or scheduler lanes, and first-class
``human`` / ``skip`` support across both discovery and review.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from migagent import (
    AgentRequest,
    Configuration,
    Done,
    Fail,
    FlowContext,
    Next,
    RunAwaitingHuman,
    ScenePolicy,
    Wait,
    Workflow,
    default_profile,
    loop_to,
    route_by,
)

from aichiver.authoring.execution_policy import GENERATION_SCENES, Scene
from aichiver.authoring.feedback import ValidationFeedback, validation_feedback
from aichiver.authoring.generation.prompts import (
    PACKAGE_ZERO_CALL,
    REVIEW_CALL,
    review_request,
)
from aichiver.authoring.generation.target_catalog import DISCOVERY_CALL
from aichiver.authoring.generation.terminal import ReviewEnvelope
from aichiver.authoring.job_models import GenerationRequest, RepeatedValidationFailure
from aichiver.authoring.state import (
    STATE_AWAITING_REVIEW,
    STATE_CANCELLED,
    STATE_FAILED,
    STATE_GENERATING,
    STATE_QUEUED,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    WorkflowConflict,
)
from aichiver.authoring.store import ApexBindingError
from aichiver.db.enums import LlmJobPhase
from aichiver.packages.contract import check_site_notes
from aichiver.packages.contracts import (
    HostProcessingError,
    PackageCallCancelled,
    PackageCallTimedOut,
    PackageContractError,
)
from aichiver.packages.layout import package_lock

if TYPE_CHECKING:
    from aichiver.authoring.jobs import WorkflowService


def builtin_review(service, job, policy, adapter, *, reason: str = ""):
    """Run a scheduler-owned decision without admitting a model in the publication lane."""
    runner = service.engine.runner
    scene = Scene.REVIEW
    cfg = policy.configuration
    primary = cfg.resolve_profile(scene.value, [scene.scope])
    profile = primary if primary.adapter == adapter else default_profile(adapter, id=adapter)
    run_id = f"job-{job.job_id}-review-{adapter}-{job.claim_epoch}"
    previous = runner.get_run(run_id)
    if previous is not None:
        request = AgentRequest.model_validate(previous["request"])
    else:
        facts = {
            "job_id": job.job_id, "candidate_commit_oid": job.candidate_commit_oid,
            "target_package_id": job.target_package_id, "apex_bindings": job.apex_bindings, "reason": reason,
        }
        request = review_request(
            cwd=service.workspaces.layout.state_root, design_principles=service.generator.design_principles(),
            facts=facts, package_zero=job.target_package_id == 0, policy=cfg,
        )
        request.metadata.update(
            job_id=job.job_id, claim_epoch=job.claim_epoch, conversation_id=job.conversation_id,
            package_id=job.target_package_id, phase="review", scene=scene.value,
            candidate_commit_oid=job.candidate_commit_oid,
        )
    rule = ScenePolicy(profiles=[profile.id], skip_output=policy.review_skip_output())
    with runner.using_configuration(Configuration(profiles=[profile], scenes={scene.value: rule})):
        result = runner.run(request, run_id=run_id, output_validator=ReviewEnvelope.model_validate)
    if result.status != "succeeded":
        raise WorkflowConflict(result.error.message if result.error else "review gate failed")
    return result.validated_output


def build_authoring_workflow(service: WorkflowService) -> Workflow:
    """Construct the declarative 5-step authoring workflow bound to ``service``."""

    def _job_and_runtime(ctx: FlowContext):
        job_id = int(ctx.data["job_id"])
        token = ctx.runtime["token"]
        deadline = ctx.runtime.get("deadline")
        cancellation = ctx.runtime["cancellation"]
        job = service._read(lambda store: store.get_job(job_id))
        return job_id, job, token, deadline, cancellation

    def _repair(job, token, key: str | list[str], failure: ValidationFeedback) -> RepeatedValidationFailure | None:
        record = [key, failure.error_type, failure.message, failure.traceback]
        if record in (job.validation_failures or ()):
            return RepeatedValidationFailure(failure)
        service._write(
            lambda store: store.request_validation_repair(
                token, feedback=failure.to_prompt(), failure=record
            )
        )
        return None

    def _fail_repeated(job_id: int, token, repeated: RepeatedValidationFailure) -> Fail:
        reason = f"同一候选重复出现相同的验证失败：{repeated.feedback}"[:2000]
        service._write(
            lambda store: store.finish(
                job_id,
                state=STATE_FAILED,
                token=token,
                llm_completed=True,
                reason=reason,
            )
        )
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
        return decision

    def _discovery_human_pause(ctx: FlowContext, _waiting: RunAwaitingHuman):
        _, _, token, _, _ = _job_and_runtime(ctx)
        service._write(lambda store: store.mark_awaiting_human(token, "站点选择等待人工决策。"))

    def _apply_discovery(ctx: FlowContext, decision) -> Any:
        job_id, _, token, _, _ = _job_and_runtime(ctx)

        def _skip(_c: FlowContext, d) -> Done:
            def apply(store):
                store.consume_llm(token)
                return store.finish(
                    job_id, state=STATE_CANCELLED, token=token, reason=f"Discovery skipped: {d.reason}"
                )

            terminal = service._write(apply)
            service._selections.pop(job_id, None)
            service._cleanup_job(terminal)
            service._release_drain(job_id)
            return Done(status="cancelled", reason=f"Discovery skipped: {d.reason}")

        def _blacklist(_c: FlowContext, d) -> Done:
            terminal = service._write(lambda store: store.finish_blacklist(token, d.reason))
            service._selections.pop(job_id, None)
            service._cleanup_job(terminal)
            service._release_drain(job_id)
            return Done(status="cancelled", reason=f"Discovery 加入主题黑名单：{d.reason}")

        def _wait(_c: FlowContext, d) -> Wait:
            after = service._write(lambda store: store.wait_for_apex(token, d.apex_id, d.reason))
            service._selections.pop(job_id, None)
            return Wait(next_step="discovery", reason=after.resolution or d.reason)

        def _create(_c: FlowContext, d) -> Next:
            service._write(lambda store: store.create_target(token, d.reason))
            service._selections.pop(job_id, None)
            return Next("generate", reason=d.reason)

        def _reuse(_c: FlowContext, d) -> Next:
            after = service._write(lambda store: store.select_existing_target(token, d.package_id, d.reason))
            service._selections.pop(job_id, None)
            if after.state == STATE_QUEUED:
                return Wait(next_step="discovery", reason=after.resolution or d.reason)
            return Next("generate", reason=d.reason)

        router = route_by(
            "action",
            {
                "skip": _skip,
                "blacklist": _blacklist,
                "wait": _wait,
                "create": _create,
                "reuse": _reuse,
            },
        )
        return router(ctx, decision)

    # ---------------------------- Step 2: Generate -----------------------------
    def generate_step(ctx: FlowContext):
        job_id, job, token, deadline, cancellation = _job_and_runtime(ctx)
        if job.state == STATE_QUEUED:
            job = service._write(lambda store: store.start_generation(token))
        service._hold_job_drain(job)
        job = service._write(lambda store: store.begin_update(token))
        package_id = job.target_package_id
        with service._package_guard(package_id), package_lock(package_id):
            base_commit = job.candidate_commit_oid or service._read(
                lambda store: store.current_commit(package_id)
            )
            if job.candidate_commit_oid is not None:
                service.repository.retain_candidate(
                    job_id=job.job_id, claim_epoch=token.epoch, commit_oid=job.candidate_commit_oid
                )
            source = service._source(package_id, base_commit)
            workspace = service.workspaces.prepare(job_id=job.job_id, source=source)
            service.workspaces.discard_other_claims(job.job_id, keep_claim_epoch=token.epoch)
            feedback = (
                None
                if job.validation_feedback is None
                else ValidationFeedback.from_prompt(job.validation_feedback)
            )
            deferred: tuple[str, Any] | None = None
            with service.generator.generation_conversation(job, cancel_event=cancellation):
                service._check_deadline(deadline)
                if job.state == STATE_VALIDATING:
                    active_id_fn = getattr(service.generator, "active_run_id", None)
                    return Next(
                        "validate",
                        context_updates={
                            "candidate_commit_oid": job.candidate_commit_oid,
                            "authoring_run_id": active_id_fn() if callable(active_id_fn) else None,
                        },
                    )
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
                        validation_feedback=feedback,
                        deadline_monotonic=deadline,
                        discovery_reason=(
                            job.resolution.removeprefix("Discovery: ") if job.resolution else None
                        ),
                    )
                )
                if submission.action == "resume":
                    deferred = ("resume", submission.reason)
                elif submission.action == "refuse":
                    deferred = ("refuse", submission.reason)
                elif submission.action == "answer":
                    if answer_base is None:
                        raise WorkflowConflict("this execution does not permit a plain answer")
                    after_answer = service.repository.workspace_tree(
                        job_id=job.job_id, claim_epoch=token.epoch, base_commit=base_commit
                    )
                    if after_answer == answer_base:
                        deferred = ("answer", submission.reason)
                    else:
                        repeated = _repair(
                            job,
                            token,
                            after_answer,
                            ValidationFeedback(
                                "SubmissionError",
                                "A plain answer changed package files. Submit the changes for validation and review.",
                            ),
                        )
                        if repeated is not None:
                            deferred = ("repeated", repeated)
                        else:
                            return Wait(next_step="generate", reason="plain answer modified package files")
                else:
                    try:
                        check_site_notes(workspace, package_id)
                        bindings = service._read(
                            lambda store: store.apex_binding_plan(job, submission.bind_apexes)
                        )
                    except (PackageContractError, ApexBindingError) as exc:
                        repeated = _repair(
                            job, token, list(submission.bind_apexes), ValidationFeedback("SubmissionError", str(exc))
                        )
                        if repeated is not None:
                            deferred = ("repeated", repeated)
                        else:
                            return Wait(next_step="generate", reason=str(exc))
                    else:
                        committed = service.repository.commit_candidate(
                            job_id=job.job_id, claim_epoch=token.epoch, base_commit=base_commit
                        )
                        service.generator.record_submission(committed, submission)
                        active_id_fn = getattr(service.generator, "active_run_id", None)
                        run_id = active_id_fn() if callable(active_id_fn) else None
                        service._write(lambda store: store.mark_validating(token, committed, bindings))
                        return Next(
                            "validate",
                            context_updates={
                                "candidate_commit_oid": committed,
                                "authoring_run_id": run_id,
                            },
                        )

            # Finish terminal DB transitions strictly after generation_conversation exits
            # so package state is never restored while the conversation is still active.
            if deferred is not None:
                kind, payload = deferred
                if kind == "resume":
                    service._write(lambda store: store.resume_current(token, payload))
                    return Done(status="succeeded", reason=payload)
                if kind == "refuse":
                    service._write(
                        lambda store: store.finish(
                            job_id,
                            state=STATE_FAILED,
                            token=token,
                            llm_completed=True,
                            reason=f"模型拒绝生成：{payload}",
                        )
                    )
                    return Fail(f"模型拒绝生成：{payload}")
                if kind == "answer":
                    terminal = service._write(lambda store: store.finish_answer(token, payload))
                    if terminal.state == STATE_AWAITING_REVIEW:
                        return Next("review", reason=payload)
                    return Done(status="succeeded", reason=payload)
                if kind == "repeated":
                    return _fail_repeated(job_id, token, payload)

    # ---------------------------- Step 3: Validate -----------------------------
    def validate_step(ctx: FlowContext):
        job_id, job, token, deadline, cancellation = _job_and_runtime(ctx)
        service._hold_job_drain(job)
        package_id = job.target_package_id
        commit = job.candidate_commit_oid
        run_id = ctx.data.get("authoring_run_id")
        with service._package_guard(package_id), package_lock(package_id):
            snapshot = None
            try:
                snapshot = service.exports.materialize(package_id=package_id, commit_oid=commit)
                report = service.candidate_validator(
                    job, snapshot, deadline_monotonic=deadline, cancellation=cancellation
                )
            except (HostProcessingError, PackageCallCancelled, PackageCallTimedOut):
                raise
            except Exception as exc:  # noqa: BLE001
                feedback = validation_feedback(exc, None if snapshot is None else snapshot.source)
                val_extra = {"run_id": run_id} if run_id else {}
                service.generator.record_validation(commit, feedback.to_prompt(), **val_extra)
                repeated = _repair(job, token, commit, feedback)
                if repeated is not None:
                    return _fail_repeated(job_id, token, repeated)
                return Wait(next_step="generate", reason="validation failed; queued for repair")
            val_extra = {"run_id": run_id} if run_id else {}
            service.generator.record_validation(commit, report.as_dict(), **val_extra)
            service._write(lambda store: store.mark_awaiting_review(token, commit))
            ctx.runtime["validation_report"] = report
            return Next("review", context_updates={"candidate_commit_oid": commit})

    # ----------------------------- Step 4: Review ------------------------------
    def review_step(ctx: FlowContext):
        _job_id, job, token, deadline, cancellation = _job_and_runtime(ctx)
        policy = ctx.runtime.get("policy") or service.execution_policy()
        if not service.automatic_review(job, policy):
            service._hold_job_drain(job)
            builtin_review(service, job, policy, "human")
            raise WorkflowConflict("human review is already settled")
        loop_rule = policy.review_loop
        with service._running_lock:
            running = service._running.get(job.job_id)
            if running is not None:
                running.review_identity = (job.candidate_commit_oid, job.claim_epoch)
        try:
            if policy.review_is_skip():
                decision = builtin_review(service, job, policy, "skip")
            else:
                if job.llm_job_id is None:
                    service._write(lambda store: store.schedule_llm(job.job_id, LlmJobPhase.REVIEW))
                    return Wait(next_step="review", reason="queued for automatic LLM review")
                snapshot = service.exports.materialize(
                    package_id=job.target_package_id, commit_oid=job.candidate_commit_oid
                )
                base_commit = service._read(lambda store: store.current_commit(job.target_package_id))
                base = service._source(job.target_package_id, base_commit)
                validation = ctx.runtime.get("validation_report")
                try:
                    decision = service.generator.review(
                        job,
                        source=snapshot.source,
                        base_source=base,
                        validation=validation,
                        deadline_monotonic=deadline,
                        cancel_event=cancellation,
                    )
                except RunAwaitingHuman:
                    service._write(
                        lambda store: store.require_manual_review(
                            token, "Automatic review escalated to human review."
                        )
                    )
                    service._hold_job_drain(job)
                    raise

            review_router = route_by(
                "action",
                {
                    "accept": Next("publish"),
                    "modify": loop_to(
                        "generate",
                        counter="review_revision",
                        max_rounds=loop_rule.max_revision_rounds,
                        on_limit=(
                            Fail(
                                f"Automatic revision limit ({loop_rule.max_revision_rounds}) reached. {decision.reason}"
                            )
                            if loop_rule.on_limit == "stop"
                            else Next(
                                "review",
                                profile_id="human",
                                reason=(
                                    f"Automatic revision limit ({loop_rule.max_revision_rounds}) reached. "
                                    f"{decision.reason}"
                                ),
                            )
                        ),
                    ),
                    "reject": Done(status="rejected", reason=decision.reason),
                },
            )
            ctx.round_counts["review_revision"] = job.review_rounds
            transition = review_router(ctx, decision)
            if isinstance(transition, Fail):
                terminal = service._write(
                    lambda store: store.finish(
                        job.job_id,
                        state=STATE_FAILED,
                        token=token,
                        reason=transition.reason,
                        llm_completed=True,
                    )
                )
                service._cleanup_job(terminal)
                service._release_drain(job.job_id)
                return transition
            if isinstance(transition, Next) and transition.step == "review" and transition.profile_id == "human":
                service._write(lambda store: store.require_manual_review(token, transition.reason))
                service._hold_job_drain(job)
                builtin_review(service, job, policy, "human", reason=transition.reason)
                raise WorkflowConflict("human review is already settled")
            after = service._write(
                lambda store: store.review(
                    job.job_id,
                    action=decision.action,
                    expected_commit_oid=job.candidate_commit_oid,
                    expected_review_epoch=job.claim_epoch,
                    instruction=decision.reason,
                    automated=True,
                )
            )
            if after.state in {STATE_FAILED, STATE_CANCELLED} or decision.action == "reject":
                service._cleanup_job(after)
                service._release_drain(job.job_id)
                return Done(status="rejected", reason=decision.reason)
            if decision.action == "modify":
                return Wait(next_step="generate", reason=decision.reason)
            return Next("publish", reason=decision.reason)
        finally:
            if running is not None:
                with service._running_lock:
                    running.review_identity = None

    # ---------------------------- Step 5: Publish ------------------------------
    def publish_step(ctx: FlowContext):
        job_id, job, token, deadline, _ = _job_and_runtime(ctx)
        service._publish(job, token, deadline)
        after = service._read(lambda store: store.get_job(job_id))
        if after.state == STATE_SUCCEEDED:
            return Done(status="succeeded", reason=after.resolution or "published")
        if after.state == STATE_GENERATING:
            return Wait(next_step="generate", reason=after.review_instruction or "activation rolled back")
        return Done(status="succeeded")

    wf = Workflow("aichiver.authoring", entry="discovery")
    wf.code_step(
        "discovery",
        discovery_step,
        calls=[DISCOVERY_CALL],
        transitions={"create / reuse": "generate", "wait / conflict": "discovery",
                     "blacklist / skip": Done(status="cancelled")},
        on_result=_apply_discovery,
        on_human_pause=_discovery_human_pause,
        label="站点选择",
        description="为新主域名选择新建包、复用已有包、等待依赖、跳过或黑名单",
    )
    wf.code_step(
        "generate",
        generate_step,
        calls=[*(scene.value for scene in sorted(GENERATION_SCENES, key=lambda s: s.value)), PACKAGE_ZERO_CALL],
        transitions={"submit": "validate", "submission feedback": "generate", "answer pending review": "review",
                     "answer / resume": Done(), "refuse / repeated failure": Fail("")},
        label="代码生成 / 修复",
        description="在隔离工作区生成或修复站点包候选并提交 Git commit",
    )
    wf.code_step(
        "validate",
        validate_step,
        transitions={"validated": "review", "repair": "generate", "repeated failure": Fail("")},
        label="生命周期验证",
        description="在可写快照内对精确候选 commit 执行结构检查与 prepare -> trial 验证",
    )
    wf.code_step(
        "review",
        review_step,
        calls=[REVIEW_CALL],
        transitions={"accept": "publish", "modify": "generate", "wait": "review",
                     "reject": Done(status="rejected"), "revision limit": Fail("")},
        label="候选审核",
        description="通过人工、自动 LLM 或 skip 默认行为裁决候选提交并控制自动返修上限",
    )
    wf.code_step(
        "publish",
        publish_step,
        transitions={"published": Done(), "activation repair": "generate"},
        label="原子发布",
        description="物化前端资产并在单一事务内运行 prepare 并切换线上版本",
    )
    return wf


__all__ = ["build_authoring_workflow"]
