"""Mount migagent's extensible conversations console over aichiver authoring workflows."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import Depends, HTTPException
from migagent import (
    ActionSpec,
    ChangeRevision,
    ChangesSpec,
    ComposerSpec,
    ConversationDetail,
    ConversationMessage,
    ConversationPage,
    ConversationsMeta,
    ConversationSummary,
    CreateSpec,
    ExecutionSection,
    FilterOption,
    FilterOptionPage,
    FilterSpec,
    HumanInputSpec,
    LinkSpec,
    MessagePage,
    NoticeItem,
    SessionFileEntry,
    SessionSummary,
    TabSpec,
)
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.packages.schemas import (
    CandidateRevision,
    Instruction,
    JobId,
    RequestPackageId,
    SourceContentLimit,
    SourceListLimit,
    SourceOffset,
)
from aichiver.api.pagination import cursor_int, decode_cursor, encode_cursor
from aichiver.authoring.execution_policy import Scene
from aichiver.authoring.generation.prompts import REVIEW_CALL
from aichiver.authoring.generation.target_catalog import DISCOVERY_CALL
from aichiver.db.enums import LlmState
from aichiver.packages.console.conversations import (
    conversation_detail,
    conversation_job_ids,
    conversation_messages,
    list_conversations,
)
from aichiver.packages.console.service import SiteAiConsoleService

_SIGNED_INT = re.compile(r"^-?\d+$")
_JOB_ID = TypeAdapter(JobId)
_PACKAGE_ID = TypeAdapter(RequestPackageId)
_INSTRUCTION = TypeAdapter(Instruction)
_STATE = TypeAdapter(LlmState)
_SCENE = TypeAdapter(Scene)
_REVISION = TypeAdapter(CandidateRevision)
_OFFSET = TypeAdapter(SourceOffset)
_CONTENT_LIMIT = TypeAdapter(SourceContentLimit)
_LIST_LIMIT = TypeAdapter(SourceListLimit)

_ACTIVE_STATES = frozenset({
    "queued",
    "waiting_dependency",
    "draining",
    "cancelling",
    "generating",
    "validating",
    "publishing",
})
_STATE_LABELS: dict[str, tuple[str, str]] = {
    "queued": ("等待执行", "warn"),
    "waiting_dependency": ("等待关联任务", "warn"),
    "draining": ("等待当前运行结束", "warn"),
    "cancelling": ("正在停止", "warn"),
    "generating": ("正在执行", "info"),
    "validating": ("正在验证", "info"),
    "awaiting_review": ("待审核", "warn"),
    "awaiting_human": ("等待人工处理", "warn"),
    "publishing": ("正在发布", "info"),
    "succeeded": ("已完成", "ok"),
    "failed": ("失败", "bad"),
    "cancelled": ("已取消", "bad"),
    "rejected": ("已拒绝", "bad"),
}
_SCENE_LABELS: dict[str, str] = {
    "discovery": "选包",
    "initial_generation": "生成",
    "manual_repair": "手动对话",
    "runtime_diagnosis": "运行修复",
    "validation_repair": "验证返修",
    "review_revision": "审核后修改",
    "activation_repair": "发布返修",
    "review": "审核",
    "authoring": "生成 / 修复",
}
_FILTER_STATES = (
    "queued",
    "draining",
    "generating",
    "validating",
    "awaiting_review",
    "awaiting_human",
    "publishing",
    "succeeded",
    "failed",
    "cancelled",
    "rejected",
    "waiting_dependency",
    "cancelling",
)
_FILTER_SCENES = (
    "discovery",
    "initial_generation",
    "manual_repair",
    "runtime_diagnosis",
    "validation_repair",
    "review_revision",
    "activation_repair",
    "review",
)


class _SendContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction: Instruction
    expected_job_id: int = Field(strict=True)
    expected_candidate_commit_oid: str | None = Field(default=None, min_length=1, max_length=64)
    expected_review_epoch: int | None = Field(default=None, strict=True, gt=0)


class _HumanSubmitPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: JobId
    expected_commit_oid: CandidateRevision | None = None
    revision: int = Field(strict=True, gt=0)
    structured_output: dict[str, Any]
    text: str = ""
    actor: str = "human"


class _JobPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: JobId


def _state_info(state: str | None) -> tuple[str, str]:
    if not state:
        return "尚未执行", "neutral"
    return _STATE_LABELS.get(state, (state, "neutral"))


def _scene_label(scene: str | None) -> str:
    return _SCENE_LABELS.get(scene, scene) if scene else "执行"


def _parse_int(adapter: TypeAdapter[int], raw: str, label: str) -> int:
    if not _SIGNED_INT.fullmatch(raw):
        raise HTTPException(422, f"invalid {label}: {raw!r}")
    try:
        return adapter.validate_python(int(raw))
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc


def _summary_model(row: Mapping[str, Any]) -> ConversationSummary:
    state = row.get("state")
    state_str = str(state) if state is not None else None
    state_label, state_tone = _state_info(state_str)
    package_id = row.get("package_id")
    meta_parts = ["待选包" if package_id is None else f"Package #{package_id}"]
    if row.get("apex_hostname"):
        meta_parts.append(str(row["apex_hostname"]))
    meta_parts.append("自动触发" if row.get("source") == "automatic" else "人工触发")
    if row.get("scene"):
        meta_parts.append(_scene_label(str(row["scene"])))
    provider_model = " / ".join(str(x) for x in (row.get("provider"), row.get("model")) if x)
    if provider_model:
        meta_parts.append(provider_model)
    return ConversationSummary(
        id=str(row["conversation_id"]),
        title=str(row["title"]),
        preview=row.get("preview"),
        state=state_str,
        state_label=state_label,
        state_tone=state_tone,
        active=bool(state_str and (state_str in _ACTIVE_STATES or state_str in {"awaiting_review", "awaiting_human"})),
        updated_at=row.get("updated_at"),
        meta_parts=meta_parts,
        target_id=None if package_id is None else str(package_id),
    )


def _message_model(row: Mapping[str, Any]) -> ConversationMessage:
    return ConversationMessage(
        id=str(row["id"]),
        sort_key=int(row["id"]),
        role="user",
        author_label="你",
        content=str(row["content"]),
        created_at=row.get("created_at"),
    )


def _session_model(row: Mapping[str, Any]) -> SessionSummary:
    label = _scene_label(row.get("scene") or row.get("phase"))
    llm_job_id = row.get("llm_job_id")
    title = f"{label} · LLM #{llm_job_id}" if llm_job_id is not None else label
    subtitle = " · ".join(str(x) for x in (row.get("provider"), row.get("model")) if x)
    state = str(row.get("state") or "")
    return SessionSummary(
        session_id=str(row["session_id"]),
        title=title,
        subtitle=subtitle,
        state=state,
        active=state == "running",
        started_at=row.get("started_at"),
        updated_at=row.get("updated_at"),
        event_bytes=int(row.get("event_bytes") or 0),
        files=[SessionFileEntry(name=str(f["name"]), size=int(f["size"])) for f in row.get("files") or ()],
        usage=dict(row.get("usage") or {}),
        initially_open=row.get("phase") != "review",
    )


def _parse_revision(revision_id: str) -> tuple[int, str]:
    job_raw, sep, commit = revision_id.partition(":")
    if not sep or not commit:
        raise LookupError("candidate revision does not exist")
    job_id = _parse_int(_JOB_ID, job_raw, "job_id")
    try:
        commit_oid = _REVISION.validate_python(commit)
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    return job_id, commit_oid


class _AichiverConversationsBridge:
    def __init__(self, db: Session, service: SiteAiConsoleService) -> None:
        self._db = db
        self._service = service

    def meta(self) -> ConversationsMeta:
        return ConversationsMeta(
            title="全部对话",
            subtitle="选包、生成、修复和审核的完整记录",
            new_button_label="新开对话",
            back_label="返回对话列表",
            empty_label="暂无符合条件的对话",
            filters=[
                FilterSpec(
                    key="package_id",
                    label="Package",
                    all_label="全部 package",
                    dynamic=True,
                    load_more_label="加载更多 package",
                ),
                FilterSpec(
                    key="state",
                    label="状态",
                    all_label="全部状态",
                    options=[
                        FilterOption(value=state, label=_state_info(state)[0])
                        for state in _FILTER_STATES
                    ],
                ),
                FilterSpec(
                    key="scene",
                    label="当前阶段",
                    all_label="全部阶段",
                    options=[
                        FilterOption(value=scene, label=_scene_label(scene))
                        for scene in _FILTER_SCENES
                    ],
                ),
            ],
            create=CreateSpec(
                enabled=True,
                title="新开对话",
                target_filter_key="package_id",
                target_label="Package",
                target_placeholder="选择 package",
                target_busy_notice="此 package 有未结束任务，请回到原对话完成任务后再发送。输入已保留。",
                instruction_label="你的要求",
                instruction_placeholder="描述需求，或询问这个 package 的行为…",
                hint="使用当前 package 的代码和知识，不带入旧会话消息。宿主等待当前运行调用结束后，才启动模型。",
                submit_label="创建并发送",
                footer_link=LinkSpec(label="新站点：前往选包 / 生成", href="/site-ai"),
            ),
            tabs=[
                TabSpec(id="chat", label="对话"),
                TabSpec(id="changes", label="改动"),
                TabSpec(id="execution", label="执行详情"),
            ],
        )

    def list_filter_options(
        self, key: str, *, cursor: str | None = None, limit: int = 50
    ) -> FilterOptionPage:
        if key != "package_id":
            raise LookupError(f"unknown filter: {key}")
        cursor_filters = {"q": "", "match": "exact"}
        before_id = (
            cursor_int(decode_cursor(cursor, "site-ai-packages", filters=cursor_filters), "package_id", minimum=None)
            if cursor
            else None
        )
        with console_errors():
            page = self._service.list_packages(
                self._db, before_id=before_id, limit=limit, offset=0, q="", match="exact",
            )
        options = []
        for row in page.rows:
            pkg_id = int(row["id"])
            has_writer = bool(row["has_writer"])
            label = f"Package #{pkg_id}"
            if pkg_id == 0:
                label += " · 默认"
            if has_writer:
                label += " · 有未结束任务"
            options.append(
                FilterOption(
                    value=str(pkg_id),
                    label=label,
                    disabled=has_writer,
                    disabled_reason=(
                        "此 package 有未结束任务，请回到原对话完成任务后再发送。输入已保留。"
                        if has_writer
                        else None
                    ),
                )
            )
        next_cursor = (
            encode_cursor("site-ai-packages", {"package_id": page.next_id}, filters=cursor_filters)
            if page.next_id is not None
            else None
        )
        return FilterOptionPage(items=options, has_more=page.has_more, next_cursor=next_cursor)

    def list_conversations(
        self, filters: Mapping[str, str], *, cursor: str | None = None, limit: int = 50
    ) -> ConversationPage:
        pkg_raw = filters.get("package_id")
        state_raw = filters.get("state")
        scene_raw = filters.get("scene")
        package_id = _parse_int(_PACKAGE_ID, pkg_raw, "package_id") if pkg_raw is not None else None
        try:
            state = _STATE.validate_python(state_raw) if state_raw is not None else None
            scene = _SCENE.validate_python(scene_raw) if scene_raw is not None else None
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        cursor_filters = {"package_id": package_id, "state": state, "scene": scene}
        with console_errors():
            before = (
                cursor_int(decode_cursor(cursor, "site-ai-conversations", filters=cursor_filters), "job_id", minimum=None)
                if cursor
                else None
            )
            page = list_conversations(
                self._db, self._service, before_id=before, limit=limit, **cursor_filters,
            )
        next_cursor = (
            encode_cursor("site-ai-conversations", {"job_id": page.next_id}, filters=cursor_filters)
            if page.next_id is not None
            else None
        )
        return ConversationPage(
            items=[_summary_model(row) for row in page.rows],
            has_more=page.has_more,
            next_cursor=next_cursor,
        )

    def create_conversation(
        self, *, target_id: str | None, instruction: str, extra: Mapping[str, Any]
    ) -> dict[str, Any]:
        del extra
        if target_id is None:
            raise HTTPException(422, "package_id is required")
        package_id = _parse_int(_PACKAGE_ID, target_id, "package_id")
        try:
            valid_instruction = _INSTRUCTION.validate_python(instruction)
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        with console_errors():
            return self._service.start_conversation(
                self._db, package_id=package_id, instruction=valid_instruction,
            )

    def get_conversation(self, conversation_id: str) -> ConversationDetail:
        cid = _parse_int(_JOB_ID, conversation_id, "conversation_id")
        with console_errors():
            result = conversation_detail(self._db, self._service, cid)
            msg_page = conversation_messages(self._db, cid)
        summary = _summary_model(result)
        jobs: list[dict[str, Any]] = list(result["jobs"])
        latest_job = max(jobs, key=lambda item: int(item["job_id"])) if jobs else None
        notices: list[NoticeItem] = []
        if result["state"] == "draining":
            notices.append(
                NoticeItem(tone="info", text="宿主正在等待 package 当前调用完成，模型尚未开始本轮工作。")
            )
        if latest_job is not None:
            if latest_job.get("state") == "awaiting_human":
                notices.append(
                    NoticeItem(tone="warn", text="当前调用点正等待人工提交决策，请在下方完成选择。")
                )
            elif latest_job.get("review_owner") == "human":
                notices.append(
                    NoticeItem(tone="info", text="本轮已完成，候选等待审核。你可以提交审核决定，或直接继续对话提出修改。")
                )
            elif latest_job.get("review_owner") == "automatic":
                notices.append(
                    NoticeItem(tone="info", text="自动审核正在执行，结束后可以继续发送。")
                )
            if latest_job.get("resolution") and latest_job.get("state") in {"failed", "cancelled", "rejected"}:
                notices.append(NoticeItem(tone="warn", text=str(latest_job["resolution"])))

        payload_context: dict[str, Any] = {}
        if latest_job is not None:
            payload_context["expected_job_id"] = int(latest_job["job_id"])
            if "modify" in (latest_job.get("allowed_actions") or ()) and latest_job.get("candidate_commit_oid"):
                payload_context["expected_candidate_commit_oid"] = latest_job["candidate_commit_oid"]
                payload_context["expected_review_epoch"] = int(latest_job["claim_epoch"])

        composer = ComposerSpec(
            visible=True,
            can_send=bool(result["can_send"] and latest_job is not None),
            disabled_reason=result.get("busy_reason") or "当前任务未结束，输入保留为草稿。",
            label="继续对话",
            placeholder="补充要求，或询问这个 package…",
            helper_text="沿用当前会话 · Ctrl / ⌘ + Enter 发送",
            submit_label="发送",
            payload_context=payload_context,
        )

        human_input: HumanInputSpec | None = None
        actions: list[ActionSpec] = []
        if latest_job is not None:
            allowed = list(latest_job.get("allowed_actions") or ())
            job_id_int = int(latest_job["job_id"])
            job_payload = {"job_id": job_id_int}
            if (
                latest_job.get("state") == "awaiting_review"
                and latest_job.get("review_owner") == "human"
                and latest_job.get("candidate_commit_oid")
            ):
                human_input = HumanInputSpec(
                    revision=int(latest_job["claim_epoch"]),
                    action_id="human_submit",
                    title="审核候选提交",
                    description="按审核调用点契约裁决当前候选提交：接受并发布、要求修改或拒绝候选。",
                    output_mode="json",
                    output_schema=REVIEW_CALL.output_schema,
                    default_value={"action": "accept", "reason": "人工审核通过"},
                    submit_label="提交审核决定",
                    payload={**job_payload, "expected_commit_oid": latest_job["candidate_commit_oid"]},
                )
            elif latest_job.get("state") == "awaiting_human":
                getter = getattr(self._service.workflow, "get_workflow_run", None)
                flow = getter(job_id_int) if callable(getter) else None
                human_input = HumanInputSpec(
                    revision=int(flow.human_revision) if flow is not None and flow.human_revision > 0 else 1,
                    action_id="human_submit",
                    title="人工站点选择（Discovery）",
                    description="按站点选择调用点契约决定新建站点包、复用已有包、等待关联任务、跳过或加入黑名单。",
                    output_mode="json",
                    output_schema=DISCOVERY_CALL.output_schema,
                    default_value=dict(
                        DISCOVERY_CALL.skip_output
                        or {"action": "create", "package_id": None, "apex_id": None, "reason": ""}
                    ),
                    submit_label="提交选包决策",
                    payload=job_payload,
                )
            if "cancel" in allowed:
                actions.append(
                    ActionSpec(id="cancel", label="取消执行", style="secondary", payload=job_payload)
                )
            if "resume" in allowed:
                resume_label = "重新执行选包" if latest_job.get("operation") == "select" else "恢复失败任务"
                actions.append(
                    ActionSpec(id="resume", label=resume_label, style="secondary", payload=job_payload)
                )

        revisions = [
            ChangeRevision(
                id=f"{item['job_id']}:{item['candidate_commit_oid'] or ''}",
                label=f"#{item['job_id']} · {_scene_label(item.get('generation_scene'))} · {_state_info(item.get('state'))[0]}",
                has_changes=bool(item.get("candidate_commit_oid")),
                commit_label=f"commit {str(item['candidate_commit_oid'])[:12]}" if item.get("candidate_commit_oid") else None,
            )
            for item in jobs
        ]
        default_rev = (
            f"{latest_job['job_id']}:{latest_job['candidate_commit_oid'] or ''}"
            if latest_job is not None
            else None
        )
        changes = ChangesSpec(
            revisions=revisions,
            default_revision_id=default_rev,
            empty_label="本轮尚无候选改动。",
            selector_label="工作流记录",
        )

        sections: list[ExecutionSection] = []
        if result.get("waiting_calls"):
            sections.append(
                ExecutionSection(title="等待中的 package 调用", open=True, json_value=result["waiting_calls"])
            )
        if latest_job is not None:
            getter = getattr(self._service.workflow, "get_workflow_run", None)
            topo_fn = getattr(self._service.workflow, "workflow_topology", None)
            flow = getter(int(latest_job["job_id"])) if callable(getter) else None
            if flow is not None:
                sections.append(
                    ExecutionSection(
                        title=f"migagent 工作流状态 · {flow.current_step or flow.state}",
                        open=False,
                        json_value={
                            "state": flow.state,
                            "current_step": flow.current_step,
                            "visit_counts": flow.visit_counts,
                            "round_counts": flow.round_counts,
                            "history": [rec.model_dump(mode="json") for rec in flow.history],
                            **({"topology": topo_fn()} if callable(topo_fn) else {}),
                        },
                    )
                )
        for item in jobs:
            sections.append(
                ExecutionSection(
                    title=f"任务 #{item['job_id']} · {_scene_label(item.get('generation_scene'))} · {_state_info(item.get('state'))[0]}",
                    open=False,
                    markdown=item.get("resolution"),
                    json_value=item,
                )
            )

        msg_cursor = (
            encode_cursor("conversation-messages", {"message_id": msg_page.next_id}, filters={"conversation_id": cid})
            if msg_page.next_id is not None
            else None
        )
        return ConversationDetail(
            **summary.model_dump(),
            messages=[_message_model(row) for row in msg_page.rows],
            messages_has_more=msg_page.has_more,
            messages_next_cursor=msg_cursor,
            sessions=[_session_model(row) for row in result["sessions"]],
            notices=notices,
            composer=composer,
            human_input=human_input,
            actions=actions,
            changes=changes,
            execution_sections=sections,
        )

    def list_messages(
        self, conversation_id: str, *, cursor: str | None = None, limit: int = 50
    ) -> MessagePage:
        cid = _parse_int(_JOB_ID, conversation_id, "conversation_id")
        with console_errors():
            before = (
                cursor_int(decode_cursor(cursor, "conversation-messages", filters={"conversation_id": cid}), "message_id", minimum=None)
                if cursor
                else None
            )
            page = conversation_messages(self._db, cid, before_id=before, limit=limit)
        next_cursor = (
            encode_cursor("conversation-messages", {"message_id": page.next_id}, filters={"conversation_id": cid})
            if page.next_id is not None
            else None
        )
        return MessagePage(
            items=[_message_model(row) for row in page.rows],
            has_more=page.has_more,
            next_cursor=next_cursor,
        )

    def send_message(
        self, conversation_id: str, *, instruction: str, context: Mapping[str, Any]
    ) -> dict[str, Any]:
        cid = _parse_int(_JOB_ID, conversation_id, "conversation_id")
        try:
            parsed = _SendContext.model_validate({**context, "instruction": instruction})
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        with console_errors():
            return self._service.send_message(
                self._db,
                conversation_id=cid,
                instruction=parsed.instruction,
                expected_job_id=parsed.expected_job_id,
                expected_commit_oid=parsed.expected_candidate_commit_oid,
                expected_review_epoch=parsed.expected_review_epoch,
            )

    def read_session_events(
        self, conversation_id: str, session_id: str, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        cid = _parse_int(_JOB_ID, conversation_id, "conversation_id")
        valid_offset = _OFFSET.validate_python(offset)
        with console_errors():
            ids = conversation_job_ids(self._db, cid)
            return self._service.conversation_audit.events(
                session_id, ids, offset=valid_offset, limit=limit,
            )

    def read_session_file(
        self, conversation_id: str, session_id: str, name: str, *, offset: int = 0, limit: int = 65_536
    ) -> dict[str, Any]:
        cid = _parse_int(_JOB_ID, conversation_id, "conversation_id")
        valid_offset = _OFFSET.validate_python(offset)
        valid_limit = _CONTENT_LIMIT.validate_python(limit)
        with console_errors():
            ids = conversation_job_ids(self._db, cid)
            return self._service.conversation_audit.file(
                session_id, ids, name, offset=valid_offset, limit=valid_limit,
            )

    def _require_conversation_job(self, conversation_id: str, job_id: int) -> None:
        cid = _parse_int(_JOB_ID, conversation_id, "conversation_id")
        ids = conversation_job_ids(self._db, cid)
        if job_id not in set(ids):
            raise LookupError("workflow does not belong to this conversation")

    def read_change_diff(
        self, conversation_id: str, revision_id: str, *, offset: int = 0, limit: int = 65_536
    ) -> dict[str, Any]:
        job_id, commit_oid = _parse_revision(revision_id)
        valid_offset = _OFFSET.validate_python(offset)
        valid_limit = _CONTENT_LIMIT.validate_python(limit)
        with console_errors():
            self._require_conversation_job(conversation_id, job_id)
            data = self._service.candidate_diff(
                self._db, job_id=job_id, expected_commit_oid=commit_oid,
                offset=valid_offset, limit=valid_limit,
            )
        base_oid = data.get("base_commit_oid")
        return {
            **data,
            "base_label": f"base {str(base_oid)[:12]}" if base_oid else "base empty",
        }

    def list_change_files(
        self, conversation_id: str, revision_id: str, *, offset: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        job_id, commit_oid = _parse_revision(revision_id)
        valid_offset = _OFFSET.validate_python(offset)
        valid_limit = _LIST_LIMIT.validate_python(limit)
        with console_errors():
            self._require_conversation_job(conversation_id, job_id)
            data = self._service.candidate_files(
                self._db, job_id=job_id, expected_commit_oid=commit_oid,
                offset=valid_offset, limit=valid_limit,
            )
        items = list(data["items"])
        total = int(data["total"])
        return {**data, "has_more": valid_offset + len(items) < total}

    def read_change_file(
        self, conversation_id: str, revision_id: str, path: str, *, offset: int = 0, limit: int = 65_536
    ) -> dict[str, Any]:
        job_id, commit_oid = _parse_revision(revision_id)
        valid_offset = _OFFSET.validate_python(offset)
        valid_limit = _CONTENT_LIMIT.validate_python(limit)
        with console_errors():
            self._require_conversation_job(conversation_id, job_id)
            data = self._service.candidate_file(
                self._db, job_id=job_id, relative_path=path, expected_commit_oid=commit_oid,
                offset=valid_offset, limit=valid_limit,
            )
        if data.get("type") == "bytes":
            size = int(data.get("size") or 0)
            return {
                "path": path,
                "content": f"[二进制文件 · {size} 字节，无法文本预览]",
                "offset": 0,
                "content_bytes": size,
                "total_bytes": size,
                "encoding": "utf-8",
            }
        return {
            "path": path,
            "content": data["content"],
            "offset": data["offset"],
            "content_bytes": data["content_bytes"],
            "total_bytes": data["size"],
            "encoding": data.get("encoding", "utf-8"),
        }

    def run_action(
        self, conversation_id: str, action_id: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        with console_errors():
            if action_id == "human_submit":
                try:
                    parsed = _HumanSubmitPayload.model_validate(payload)
                except ValidationError as exc:
                    raise HTTPException(422, str(exc)) from exc
                self._require_conversation_job(conversation_id, parsed.job_id)
                return self._service.submit_human(
                    job_id=parsed.job_id,
                    revision=parsed.revision,
                    structured_output=parsed.structured_output,
                    actor=parsed.actor,
                    expected_commit_oid=parsed.expected_commit_oid,
                )
            if action_id in {"cancel", "resume"}:
                try:
                    parsed_job = _JobPayload.model_validate(payload)
                except ValidationError as exc:
                    raise HTTPException(422, str(exc)) from exc
                self._require_conversation_job(conversation_id, parsed_job.job_id)
                if action_id == "cancel":
                    return self._service.cancel_job(job_id=parsed_job.job_id)
                return self._service.resume_job(job_id=parsed_job.job_id)
            raise LookupError(f"unsupported action: {action_id}")


def conversations_bridge(
    db: Annotated[Session, Depends(db_session)],
    service: Annotated[SiteAiConsoleService, Depends(console_service)],
) -> _AichiverConversationsBridge:
    return _AichiverConversationsBridge(db, service)


__all__ = ["conversations_bridge"]
