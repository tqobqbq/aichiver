from __future__ import annotations

import json

import pytest
from migagent import FileRunStore

from aichiver.authoring.conversations import ConversationAudit, event_blocks


def create_run(tmp_path, *, job_id=3, phase="authoring", state="running", scene="manual_repair"):
    store = FileRunStore(tmp_path, event_projector=event_blocks)
    run_id = f"job-{job_id}-{phase}-example"
    run_dir = tmp_path / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    store.save_checkpoint(
        run_id,
        {
            "version": 1,
            "run_id": run_id,
            "state": state,
            "started_at": "2026-11-06T12:00:00+00:00",
            "updated_at": "2026-11-06T12:00:05+00:00",
            "request": {
                "prompt": "full prompt",
                "cwd": str(tmp_path),
                "scene": scene,
                "metadata": {"job_id": job_id, "phase": phase, "scene": scene},
            },
            "attempts": [
                {
                    "number": 1,
                    "profile": {"id": "default", "name": "Codex", "adapter": "codex", "model": "test-model"},
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                    "usage_status": "complete",
                    "elapsed_seconds": 0.5,
                }
            ],
        },
    )
    return store, run_id, run_dir


def line(event):
    return (json.dumps(event, ensure_ascii=False) + "\n").encode()


def test_live_reader_does_not_consume_partial_record_and_resumes_at_exact_offset(tmp_path):
    _, run_id, root = create_run(tmp_path)
    first = line({"event": "message", "provider": "codex", "role": "assistant", "text": "你好", "attempt": 1})
    second = line({
        "event": "tool", "provider": "codex", "block_id": "tool-1", "name": "exec_command",
        "tool_kind": "shell", "status": "completed", "summary": "pwd", "input": "pwd",
        "output": "/workspace", "attempt": 1,
    })
    events = root / "events.jsonl"
    events.write_bytes(first + second[:20])
    audit = ConversationAudit(tmp_path)

    page = audit.events(run_id, [3], offset=0, limit=10)
    assert page["next_offset"] == len(first)
    assert page["has_more"] is False
    assert page["active"] is True
    assert page["items"][0]["attempt"] == 1
    assert page["items"][0]["blocks"] == [{"kind": "message", "role": "assistant", "text": "你好"}]

    with events.open("ab") as stream:
        stream.write(second[20:])
    followup = audit.events(run_id, [3], offset=page["next_offset"], limit=10)
    assert len(followup["items"]) == 1
    assert followup["items"][0]["id"] == f"{run_id}:{len(first)}"
    assert followup["items"][0]["blocks"][0]["output"] == "/workspace"
    assert followup["items"][0]["blocks"][0]["tool_kind"] == "shell"
    assert followup["next_offset"] == len(first + second)


def test_event_pagination_preserves_unknown_events_and_marks_complete_remaining_rows(tmp_path):
    _, run_id, root = create_run(tmp_path, state="succeeded")
    unknown = {
        "event": "future_provider_event",
        "arbitrary": {"payload": [1, 2, 3]},
        "turn": 2,
        "timestamp": "2026-11-06T12:00:00+00:00",
    }
    raw = line(unknown)
    root.joinpath("events.jsonl").write_bytes(
        raw + line({"event": "turn_completed", "value": {"action": "answer", "reason": "解释"}})
    )
    audit = ConversationAudit(tmp_path)

    first = audit.events(run_id, [3], offset=0, limit=1)
    assert first["has_more"] is True
    assert first["active"] is False
    assert first["items"][0]["type"] == "future_provider_event"
    assert first["items"][0]["raw"] == unknown
    assert first["items"][0]["turn"] == 2
    assert first["items"][0]["blocks"][0]["visible"] is False
    second = audit.events(run_id, [3], offset=first["next_offset"], limit=1)
    assert second["items"][0]["blocks"][0]["text"] == "解释"
    assert second["items"][0]["blocks"][0]["visible"] is True
    assert second["has_more"] is False
    with pytest.raises(ValueError, match="complete record"):
        audit.events(run_id, [3], offset=1, limit=1)


def test_session_and_file_reads_are_limited_to_conversation_jobs(tmp_path):
    _, run_id, root = create_run(tmp_path)
    audit = ConversationAudit(tmp_path)
    for identity in (run_id, "../" + run_id):
        with pytest.raises(LookupError):
            audit.events(identity, [4], offset=0, limit=10)
    root.joinpath("secret.txt").write_text("not an audit file")
    with pytest.raises(LookupError):
        audit.file(run_id, [3], "secret.txt", offset=0, limit=100)
    with pytest.raises(LookupError):
        audit.file(run_id, [3], "../checkpoint.json", offset=0, limit=100)
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    attempt = root / "attempt-0001"
    attempt.mkdir()
    attempt.joinpath("request.json").symlink_to(outside / "request.json")
    outside.joinpath("request.json").write_text("outside file")
    with pytest.raises(LookupError):
        audit.file(run_id, [3], "attempt-0001/request.json", offset=0, limit=100)


def test_audit_file_pagination_preserves_unicode_and_full_content(tmp_path):
    _, run_id, root = create_run(tmp_path)
    content = "说明：这是完整输入。" * 30
    attempt = root / "attempt-0001"
    attempt.mkdir()
    attempt.joinpath("prompt.txt").write_text(content, encoding="utf-8")
    audit = ConversationAudit(tmp_path)
    offset, chunks = 0, []
    while True:
        page = audit.file(run_id, [3], "attempt-0001/prompt.txt", offset=offset, limit=10)
        chunks.append(page["content"])
        offset += page["content_bytes"]
        if offset == page["total_bytes"]:
            break
    assert "".join(chunks) == content


def test_session_catalog_keeps_phases_and_usage_from_file_run_store(tmp_path):
    _, _auth_id, auth_dir = create_run(tmp_path, phase="authoring")
    _, _rev_id, rev_dir = create_run(tmp_path, phase="review", state="succeeded", scene="review")
    cp = json.loads((rev_dir / "checkpoint.json").read_text())
    cp["started_at"] = "2026-11-06T12:01:00+00:00"
    (rev_dir / "checkpoint.json").write_text(json.dumps(cp))
    attempt = auth_dir / "attempt-0001"
    attempt.mkdir()
    attempt.joinpath("request.json").write_text('{"prompt":"actual input"}')
    rows = ConversationAudit(tmp_path).sessions([3])
    assert [row["phase"] for row in rows] == ["authoring", "review"]
    assert rows[0]["usage"]["input_tokens"] == 10
    assert rows[0]["started_at"] == "2026-11-06T12:00:00+00:00"
    assert "attempt-0001/request.json" in [file["name"] for file in rows[0]["files"]]


def test_chat_projects_attempt_prompt_from_file_run_store(tmp_path):
    _, run_id, root = create_run(tmp_path)
    attempt = root / "attempt-0002"
    attempt.mkdir()
    attempt.joinpath("prompt.txt").write_text("只修改分页。\n保留原有逻辑。", encoding="utf-8")
    started = {"event": "attempt_started", "attempt": 2, "adapter": "codex", "model": "gpt-test", "resumed": True}
    root.joinpath("events.jsonl").write_bytes(line(started))
    page = ConversationAudit(tmp_path).events(run_id, [3], offset=0, limit=10)
    assert page["items"][0]["raw"] == started
    assert page["items"][0]["blocks"][0] == {
        "kind": "prompt", "role": "user", "block_id": "attempt-0002-prompt",
        "text": "只修改分页。\n保留原有逻辑。", "prompt_kind": "delta", "attempt": 2, "resumed": True,
    }


def test_message_projection_unwraps_aichiver_envelope_reason_and_delegates_migagent_events():
    envelope = json.dumps({"action": "answer", "reason": "按下一页链接遍历。", "bind_apexes": []}, ensure_ascii=False)
    assert event_blocks({"event": "message", "role": "assistant", "block_id": "m1", "text": envelope}) == [
        {"kind": "message", "role": "assistant", "block_id": "m1", "text": "按下一页链接遍历。"}
    ]
    plan = event_blocks({
        "event": "plan", "block_id": "p1", "explanation": "继续验证",
        "items": [{"text": "运行测试", "status": "in_progress"}],
    })[0]
    assert plan == {"kind": "plan", "block_id": "p1", "text": "继续验证", "items": [{"text": "运行测试", "status": "in_progress"}]}

    submitted = event_blocks({"event": "candidate_submitted"})[0]
    validated = event_blocks({"event": "validation_completed"})[0]
    interrupted = event_blocks({"event": "turn_interrupted"})[0]
    failed = event_blocks({"event": "turn_failed", "error": "LLMError"})[0]
    assert submitted["visible"] is True and "候选改动" in submitted["text"]
    assert validated["visible"] is True and "验证已完成" in validated["text"]
    assert interrupted["visible"] is True and interrupted["status"] == "failed"
    assert failed["visible"] is True and failed["text"] == "LLMError"


@pytest.mark.parametrize("reason,explanation", [
    ("session_unavailable", "原模型会话无法继续"), ("incompatible_profile", "模型已切换"),
])
def test_migagent_lifecycle_events_project_context_reset_and_retry_details(reason, explanation):
    block = event_blocks({"event": "session_reset", "reason": reason, "adapter": "claude", "model": "configured-model"})[0]
    assert block["name"] == "session_reset" and block["visible"] is True
    assert explanation in block["text"] and "configured-model" in block["text"]
    assert "本轮未继承旧上下文" in block["text"] and "旧聊天记录仍保留" in block["text"]

    started = event_blocks({"event": "attempt_started", "adapter": "codex", "model": "actual-model", "resumed": True})[0]
    assert started["visible"] is False and "codex · actual-model" in started["text"]

    retry = event_blocks({"event": "retry_scheduled", "retry": 2, "max_retries": 3, "delay_seconds": 5, "timed_out": True})[0]
    assert retry["visible"] is True and "调用超时" in retry["text"] and "5 秒后" in retry["text"] and "第 2 / 3 次重试" in retry["text"]


def test_review_evidence_reads_from_file_run_store_artifacts_only_for_matching_commit(tmp_path):
    store, run_id, _ = create_run(tmp_path, job_id=7, phase="authoring", state="succeeded")
    expected = {"candidate_commit_oid": "a" * 40, "status": "ok", "not_covered": ["committed_call_reentry"]}
    store.save_artifact(run_id, "validation-01.json", expected)
    store.save_artifact(run_id, "validation-02.json", {"candidate_commit_oid": "b" * 40, "status": "error"})
    assert ConversationAudit(tmp_path).candidate_evidence(7, "a" * 40)["validation"] == expected
    assert ConversationAudit(tmp_path).candidate_evidence(8, "a" * 40)["validation"] is None


def test_session_projection_uses_migagent_checkpoint_summary_and_human_fallback(tmp_path):
    store = FileRunStore(tmp_path, event_projector=event_blocks)
    run_id = "job-5-review-human"
    (tmp_path / run_id).mkdir(parents=True, exist_ok=True)
    store.save_checkpoint(
        run_id,
        {
            "version": 1,
            "run_id": run_id,
            "state": "awaiting_human",
            "started_at": "2026-11-06T12:00:00+00:00",
            "updated_at": "2026-11-06T12:00:01+00:00",
            "request": {"prompt": "review", "cwd": str(tmp_path), "scene": "review", "metadata": {"job_id": 5}},
            "attempts": [],
            "human_request": {"scene": "review", "revision": 1},
            "waiting_reason": "awaiting reviewer decision",
        },
    )
    rows = ConversationAudit(store).sessions([5])
    assert len(rows) == 1
    assert rows[0]["provider"] == "human"
    assert rows[0]["model"] is None
    assert rows[0]["reason"] == "awaiting reviewer decision"
    assert rows[0]["usage"]["usage_status"] == "unavailable"
    assert rows[0]["usage"]["input_tokens"] == 0
