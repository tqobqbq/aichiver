from __future__ import annotations

import json

import pytest

from aichiver.authoring.conversations import ConversationAudit, event_blocks


def session(tmp_path, *, job_id=3, phase="authoring", state="running"):
    root = tmp_path / f"job-{job_id}-{phase}-example"
    root.mkdir()
    root.joinpath("session.json").write_text(json.dumps({
        "job_id": job_id, "state": state, "phase": phase, "scene": "manual_repair",
        "config": {"adapter": "codex", "model": "test-model"},
        "turns": [{"input_tokens": 10, "output_tokens": 5, "elapsed_seconds": 0.5}],
    }))
    return root


def line(event):
    return (json.dumps(event, ensure_ascii=False) + "\n").encode()


def test_live_reader_does_not_consume_partial_record_and_resumes_at_exact_offset(tmp_path):
    root = session(tmp_path)
    first = line({"type": "item.completed", "item": {"type": "agent_message", "text": "你好"}})
    second = line({"type": "item.completed", "item": {"type": "command_execution", "id": "tool-1", "command": "pwd", "aggregated_output": "/workspace"}})
    events = root / "events.jsonl"
    events.write_bytes(first + second[:20])
    audit = ConversationAudit(tmp_path)

    page = audit.events(root.name, [3], offset=0, limit=10)
    assert page["next_offset"] == len(first)
    assert page["has_more"] is False
    assert page["active"] is True
    assert page["items"][0]["blocks"] == [{"kind": "message", "role": "assistant", "text": "你好"}]

    with events.open("ab") as stream:
        stream.write(second[20:])
    followup = audit.events(root.name, [3], offset=page["next_offset"], limit=10)
    assert len(followup["items"]) == 1
    assert followup["items"][0]["id"] == f"{root.name}:{len(first)}"
    assert followup["items"][0]["blocks"][0]["output"] == "/workspace"
    assert followup["next_offset"] == len(first + second)


def test_event_pagination_preserves_unknown_events_and_marks_complete_remaining_rows(tmp_path):
    root = session(tmp_path, state="completed")
    unknown = {"type": "future_provider_event", "arbitrary": {"payload": [1, 2, 3]}, "_audit": {"turn": 2, "phase": "review", "received_at": "2026-11-06T12:00:00+00:00"}}
    raw = line(unknown)
    root.joinpath("events.jsonl").write_bytes(raw + line({"event": "turn_completed", "value": {"action": "answer", "reason": "解释"}}))
    audit = ConversationAudit(tmp_path)

    first = audit.events(root.name, [3], offset=0, limit=1)
    assert first["has_more"] is True
    assert first["active"] is False
    assert first["items"][0]["raw"] == unknown
    assert first["items"][0]["turn"] == 2
    second = audit.events(root.name, [3], offset=first["next_offset"], limit=1)
    assert second["items"][0]["blocks"][0]["text"] == "解释"
    assert second["has_more"] is False
    with pytest.raises(ValueError, match="complete record"):
        audit.events(root.name, [3], offset=1, limit=1)


def test_session_and_file_reads_are_limited_to_conversation_jobs(tmp_path):
    root = session(tmp_path)
    audit = ConversationAudit(tmp_path)
    for identity in (root.name, "../" + root.name):
        with pytest.raises(LookupError):
            audit.events(identity, [4], offset=0, limit=10)
    root.joinpath("secret.txt").write_text("not an audit file")
    with pytest.raises(LookupError):
        audit.file(root.name, [3], "secret.txt", offset=0, limit=100)
    with pytest.raises(LookupError):
        audit.file(root.name, [3], "../session.json", offset=0, limit=100)
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    root.joinpath("request-01-01.json").symlink_to(outside / "request.json")
    outside.joinpath("request.json").write_text("outside file")
    with pytest.raises(LookupError):
        audit.file(root.name, [3], "request-01-01.json", offset=0, limit=100)


def test_audit_file_pagination_preserves_unicode_and_full_content(tmp_path):
    root = session(tmp_path)
    content = "说明：这是完整输入。" * 30
    root.joinpath("prompt-01-authoring.md").write_text(content)
    audit = ConversationAudit(tmp_path)
    offset, chunks = 0, []
    while True:
        page = audit.file(root.name, [3], "prompt-01-authoring.md", offset=offset, limit=10)
        chunks.append(page["content"])
        offset += page["content_bytes"]
        if offset == page["total_bytes"]:
            break
    assert "".join(chunks) == content
    with pytest.raises(ValueError, match="UTF-8"):
        audit.file(root.name, [3], "prompt-01-authoring.md", offset=1, limit=10)


def test_codex_and_claude_tool_calls_keep_matching_identity_and_full_results():
    codex = event_blocks({"type": "item.completed", "item": {
        "type": "commandExecution", "id": "c1", "command": "python check.py",
        "aggregatedOutput": "x" * 100_000, "exitCode": 2, "durationMs": 1500,
    }})[0]
    assert codex["tool_id"] == "c1" and codex["output"] == "x" * 100_000
    assert codex["exit_code"] == 2 and codex["elapsed_seconds"] == 1.5
    assert codex["status"] == "failed"
    use = event_blocks({"type": "assistant", "message": {"content": [
        {"type": "thinking", "thinking": "检查结果"},
        {"type": "tool_use", "id": "a1", "name": "Bash", "input": {"command": "pwd"}},
    ]}})
    result = event_blocks({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "a1", "content": [{"type": "text", "text": "/workspace"}], "is_error": False},
    ]}})[0]
    assert use[0] == {"kind": "reasoning", "text": "检查结果"}
    assert use[1]["tool_id"] == result["tool_id"] == "a1"
    assert result["output"] == [{"type": "text", "text": "/workspace"}]
    assert use[1]["status"] == "running" and result["status"] == "completed"
    assert event_blocks({"type": "item.started", "item": {"type": "agent_message", "text": ""}}) == []


def test_session_catalog_keeps_phases_and_usage_without_reading_whole_log(tmp_path):
    authoring = session(tmp_path)
    review = session(tmp_path, phase="review", state="completed")
    authoring.joinpath("events.jsonl").write_bytes(line({"event": "turn_started", "_audit": {"received_at": "2026-11-06T12:00:00+00:00"}}))
    review.joinpath("events.jsonl").write_bytes(line({"event": "turn_started", "_audit": {"received_at": "2026-11-06T12:01:00+00:00"}}))
    authoring.joinpath("request-01-01.json").write_text('{"prompt":"actual input"}')
    rows = ConversationAudit(tmp_path).sessions([3])
    assert [row["phase"] for row in rows] == ["authoring", "review"]
    assert rows[0]["usage"]["input_tokens"] == 10
    assert rows[0]["started_at"] == "2026-11-06T12:00:00+00:00"
    assert "request-01-01.json" in [file["name"] for file in rows[0]["files"]]


def test_chat_uses_the_actual_request_prompt_instead_of_the_recovery_context(tmp_path):
    root = session(tmp_path)
    root.joinpath("prompt-01-authoring.md").write_text("完整恢复上下文，不是本次实际输入")
    root.joinpath("request-01-02.json").write_text(json.dumps({
        "prompt": "只修改分页。\n保留原有逻辑。", "prompt_kind": "delta", "attempt": 2,
        "continuation": "existing-session", "context_prompt_file": "prompt-01-authoring.md",
    }))
    prepared = {"event": "llm_request_prepared", "request_file": "request-01-02.json", "turn": 1}
    root.joinpath("events.jsonl").write_bytes(line(prepared))
    page = ConversationAudit(tmp_path).events(root.name, [3], offset=0, limit=10)
    assert page["items"][0]["raw"] == prepared
    assert page["items"][0]["blocks"] == [{
        "kind": "prompt", "role": "user", "message_id": "request-01-02.json",
        "text": "只修改分页。\n保留原有逻辑。", "prompt_kind": "delta", "attempt": 2, "resumed": True,
    }]


def test_missing_or_escaped_request_file_never_fabricates_a_prompt(tmp_path):
    root = session(tmp_path)
    outside = tmp_path / "request-01-01.json"
    outside.write_text(json.dumps({"prompt": "private outside text", "attempt": 1}))
    root.joinpath("request-01-01.json").symlink_to(outside)
    events = [
        {"event": "llm_request_prepared", "request_file": name}
        for name in ("../request-01-01.json", "request-01-01.json", "request-01-02.json")
    ]
    root.joinpath("events.jsonl").write_bytes(b"".join(map(line, events)))
    rows = ConversationAudit(tmp_path).events(root.name, [3], offset=0, limit=10)["items"]
    assert all(row["blocks"][0]["name"] == "prompt_unavailable" for row in rows)
    assert "private outside text" not in json.dumps(rows)


def test_plans_are_readable_and_updates_share_a_tool_identity():
    todo = event_blocks({"type": "item.updated", "item": {"type": "todo_list", "id": "plan-1", "items": [
        {"text": "检查分页", "completed": True}, {"text": "验证末页", "completed": False},
    ]}})[0]
    assert todo["name"] == "计划" and todo["tool_id"] == "plan-1"
    assert todo["input"] == "✓ 检查分页\n○ 验证末页"
    native = event_blocks({"method": "turn/plan/updated", "params": {"explanation": "继续验证", "plan": [
        {"step": "运行测试", "status": "in_progress"},
    ]}})[0]
    assert native["input"] == "→ 运行测试"
    claude = event_blocks({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "todos", "name": "TodoWrite", "input": {"todos": [{"content": "修改脚本", "status": "completed"}]}},
    ]}})[0]
    assert claude["input"] == "✓ 修改脚本"


def test_message_updates_have_stable_ids_without_collapsing_distinct_claude_blocks():
    updates = [event_blocks({"type": kind, "item": {
        "type": "agent_message", "id": "message-1", "text": text,
    }})[0] for kind, text in (
        ("item.started", ""), ("item.updated", "正在检查"), ("item.completed", "检查完成"),
    )]
    assert [block["message_id"] for block in updates] == ["message-1"] * 3
    assert [block["text"] for block in updates] == ["", "正在检查", "检查完成"]
    first = {"type": "assistant", "message": {"id": "claude-message", "content": [
        {"type": "text", "text": "先检查分页"}, {"type": "text", "text": "然后补充验证"},
    ]}}
    blocks = event_blocks(first)
    assert blocks == event_blocks(first)
    assert [block["block_index"] for block in blocks] == [0, 1]
    assert all(block["message_id"] == "claude-message" for block in blocks)
    separately_emitted = event_blocks({"type": "assistant", "message": {"id": "claude-message", "content": [
        {"type": "text", "text": "验证已经完成"},
    ]}})[0]
    assert separately_emitted["message_id"] == blocks[0]["message_id"]
    assert separately_emitted["block_index"] == blocks[0]["block_index"]
    assert separately_emitted["text"] != blocks[0]["text"]


@pytest.mark.parametrize("reason,explanation", [
    ("session_unavailable", "原模型会话无法继续"), ("provider_changed", "模型已切换"),
])
def test_context_reset_explicitly_explains_the_history_boundary(reason, explanation):
    block = event_blocks({"event": "conversation_context_reset", "reason": reason, "adapter": "claude", "model": "configured-model"})[0]
    assert block["name"] == "conversation_context_reset"
    assert explanation in block["text"]
    assert "configured-model" in block["text"]
    assert "本轮未继承旧上下文" in block["text"]
    assert "旧聊天记录仍保留" in block["text"]


def test_retry_and_profile_status_show_the_recorded_model_and_retry_details():
    profile = event_blocks({"event": "llm_profile_started", "adapter": "codex", "model": "actual-model", "resumed": True})[0]
    assert "codex · actual-model" in profile["text"] and "继续模型会话" in profile["text"]
    retry = event_blocks({"event": "llm_retry_scheduled", "retry": 2, "max_retries": 3, "delay_seconds": 5, "timed_out": True})[0]
    assert "调用超时" in retry["text"] and "5 秒后" in retry["text"] and "第 2 / 3 次重试" in retry["text"]


def test_review_evidence_never_uses_a_different_candidate(tmp_path):
    import json
    from aichiver.authoring.conversations import ConversationAudit
    root = tmp_path / 'job-7-authoring-example'
    root.mkdir()
    expected = {'candidate_commit_oid': 'a' * 40, 'status': 'ok', 'not_covered': ['committed_call_reentry']}
    (root / 'validation-01.json').write_text(json.dumps(expected))
    (root / 'validation-02.json').write_text(json.dumps({'candidate_commit_oid': 'b' * 40, 'status': 'error'}))
    assert ConversationAudit(tmp_path).candidate_evidence(7, 'a' * 40)['validation'] == expected
    assert ConversationAudit(tmp_path).candidate_evidence(8, 'a' * 40)['validation'] is None
