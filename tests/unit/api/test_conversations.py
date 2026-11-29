from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from aichiver.api.deps import db_session
from aichiver.api.packages import router
from aichiver.api.packages.dependencies import console_service
from aichiver.api.pagination import CursorError
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.db.models import (
    ApexDomain,
    AuthoringWorkflow,
    Base,
    LlmConversation,
    LlmConversationMessage,
    SiteAiPackage,
)
from aichiver.packages.console.service import SiteAiConsoleService

BASE = "/api/site-ai/llm-config/conversations"
API = f"{BASE}/api"


@pytest.fixture
def conversation_client(tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in (
        ApexDomain, SiteAiPackage, LlmConversation, LlmConversationMessage, AuthoringWorkflow,
    )])
    with Session(engine) as db:
        db.add_all([SiteAiPackage(id=1, current_commit_oid="a" * 40), SiteAiPackage(id=2, current_commit_oid="b" * 40)])
        db.add_all([LlmConversation(id=1, title="解释分页", source="manual"), LlmConversation(id=2, title="自动修复", source="automatic")])
        db.add_all([
            AuthoringWorkflow(id=1, conversation_id=1, target_package_id=1, operation="repair", state="succeeded", generation_scene="manual_repair"),
            AuthoringWorkflow(id=2, conversation_id=2, target_package_id=2, operation="repair", state="awaiting_review", generation_scene="runtime_diagnosis", candidate_commit_oid="c" * 40, claim_epoch=1),
            AuthoringWorkflow(id=3, conversation_id=1, target_package_id=1, operation="repair", state="succeeded", generation_scene="manual_repair"),
        ])
        db.add_all([
            LlmConversationMessage(id=1, conversation_id=1, job_id=1, content="修复分页", created_at=datetime(2026, 11, 6, 12, tzinfo=UTC)),
            LlmConversationMessage(id=2, conversation_id=1, job_id=3, content="解释刚才的改动", created_at=datetime(2026, 11, 6, 13, tzinfo=UTC)),
        ])
        db.commit()
        automatic_review = Mock(return_value=False)
        workflow = SimpleNamespace(
            generator=SimpleNamespace(audit_root=tmp_path),
            execution_policy=default_execution_policy,
            automatic_review=automatic_review,
            resumable=lambda _job: False,
            package_runtime=SimpleNamespace(status_snapshot=lambda: {"runs": []}),
        )
        console = SiteAiConsoleService(layout=None, exports=None, workflow=workflow)
        app = FastAPI()

        @app.exception_handler(CursorError)
        async def _cursor_error(_request, exc: CursorError):
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=400, content={"detail": str(exc)})

        app.include_router(router)
        app.dependency_overrides[db_session] = lambda: db
        app.dependency_overrides[console_service] = lambda: console
        with TestClient(app) as client:
            yield client, db, console, tmp_path
    engine.dispose()


def test_panel_assets_meta_and_filter_options_are_served_by_migagent(conversation_client):
    client, _, _, _ = conversation_client
    for asset in (
        "", "panel.js", "ui.js", "ui.css", "mdast.js", "markdown.js", "transcript.js",
        "conversations-list.js", "conversations-detail.js",
    ):
        resp = client.get(f"{BASE}/{asset}")
        assert resp.status_code == 200 and resp.content
    assert client.get(f"{BASE}/not-an-asset.js").status_code == 404
    for asset in ("panel.js", "panel-settings.js", "panel-calls.js", "panel-records.js", "ui.css"):
        resp = client.get(f"/api/site-ai/llm-config/{asset}")
        assert resp.status_code == 200 and resp.content
    assert client.get("/api/site-ai/llm-config/not-an-asset.js").status_code == 404
    meta = client.get(f"{API}/meta").json()
    assert [tab["id"] for tab in meta["tabs"]] == ["chat", "changes", "execution"]
    assert [f["key"] for f in meta["filters"]] == ["package_id", "state", "scene"]
    assert meta["create"]["target_filter_key"] == "package_id"
    pkg_opts = client.get(f"{API}/filter-options/package_id").json()
    assert {item["value"] for item in pkg_opts["items"]} == {"1", "2"}


def test_list_is_one_row_per_conversation_and_filters_latest_execution(conversation_client):
    client, _, _, _ = conversation_client
    first = client.get(f"{API}/conversations", params={"limit": 1}).json()
    assert [row["id"] for row in first["items"]] == ["1"]
    assert first["has_more"] is True
    second = client.get(f"{API}/conversations", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert [row["id"] for row in second["items"]] == ["2"]
    assert second["has_more"] is False
    scoped = client.get(f"{API}/conversations", params={"package_id": "2", "state": "awaiting_review"}).json()
    assert [row["id"] for row in scoped["items"]] == ["2"]
    reviews = client.get(f"{API}/conversations", params={"scene": "review"}).json()
    assert [row["id"] for row in reviews["items"]] == ["2"]
    mismatch = client.get(f"{API}/conversations", params={"package_id": "2", "cursor": first["next_cursor"]})
    assert mismatch.status_code == 400


def test_detail_preserves_messages_jobs_review_context_and_actions(conversation_client):
    client, _, console, _ = conversation_client
    detail = client.get(f"{API}/conversations/1").json()
    assert detail["composer"]["can_send"] is True
    assert detail["composer"]["payload_context"] == {"expected_job_id": 3}
    assert [message["content"] for message in detail["messages"]] == ["修复分页", "解释刚才的改动"]
    assert len(detail["execution_sections"]) == 2
    waiting = client.get(f"{API}/conversations/2").json()
    assert waiting["composer"]["can_send"] is True
    assert waiting["composer"]["payload_context"] == {
        "expected_job_id": 2,
        "expected_candidate_commit_oid": "c" * 40,
        "expected_review_epoch": 1,
    }
    assert waiting["human_input"] is not None
    assert waiting["human_input"]["action_id"] == "human_submit"
    assert waiting["human_input"]["revision"] == 1
    assert waiting["human_input"]["output_mode"] == "json"
    assert waiting["human_input"]["output_schema"]["properties"]["action"]["enum"] == ["accept", "modify", "reject"]
    assert {a["id"] for a in waiting["actions"]} == {"cancel"}
    console.workflow.automatic_review.return_value = True
    reviewing = client.get(f"{API}/conversations/2").json()
    assert reviewing["human_input"] is None
    assert reviewing["composer"]["can_send"] is False
    assert reviewing["composer"]["disabled_reason"]


def test_another_writer_blocks_historical_conversation(conversation_client):
    client, db, _, _ = conversation_client
    db.add(LlmConversation(id=3, title="另一个修改", source="manual"))
    db.add(AuthoringWorkflow(id=4, conversation_id=3, target_package_id=1, operation="repair", state="queued", generation_scene="manual_repair"))
    db.commit()
    payload = client.get(f"{API}/conversations/1").json()
    assert payload["composer"]["can_send"] is False
    assert "#4" in payload["composer"]["disabled_reason"]


def test_user_message_history_is_paginated_without_truncation_or_scope_leaks(conversation_client):
    client, db, _, _ = conversation_client
    for message_id in range(3, 56):
        db.add(LlmConversationMessage(id=message_id, conversation_id=1, job_id=3, content=f"message {message_id}"))
    db.commit()
    detail = client.get(f"{API}/conversations/1").json()
    assert [int(message["id"]) for message in detail["messages"]] == list(range(6, 56))
    assert detail["messages_has_more"] is True
    cursor = detail["messages_next_cursor"]
    previous = client.get(f"{API}/conversations/1/messages", params={"cursor": cursor}).json()
    assert [int(message["id"]) for message in previous["items"]] == [1, 2, 3, 4, 5]
    assert previous["has_more"] is False
    assert client.get(f"{API}/conversations/2/messages", params={"cursor": cursor}).status_code == 400


def test_audit_routes_check_conversation_membership_and_return_real_input(conversation_client):
    client, _, _, root = conversation_client
    session_id = "job-3-authoring-test"
    session = root / session_id
    session.mkdir()
    session.joinpath("checkpoint.json").write_text(json.dumps({"run_id": session_id, "state": "succeeded"}))
    session.joinpath("events.jsonl").write_text(
        json.dumps({"event": "message", "provider": "codex", "role": "assistant", "text": "解释完成"}) + "\n"
    )
    attempt = session / "attempt-0001"
    attempt.mkdir()
    attempt.joinpath("request.json").write_text('{"prompt":"actual provider input"}')
    path = f"{API}/conversations/1/sessions/{session_id}"
    response = client.get(path + "/events")
    assert response.status_code == 200
    assert response.json()["items"][0]["blocks"][0]["text"] == "解释完成"
    actual = client.get(path + "/files/attempt-0001/request.json").json()
    assert json.loads(actual["content"])["prompt"] == "actual provider input"
    assert client.get(path.replace("conversations/1", "conversations/2") + "/events").status_code == 404
    assert client.get(path + "/events", params={"offset": 1}).status_code == 400


def test_posts_changes_and_actions_forward_explicit_identities_and_check_membership(conversation_client):
    client, _, console, _ = conversation_client
    console.start_conversation = Mock(return_value={"conversation_id": 7, "job_id": 9, "state": "queued"})
    console.send_message = Mock(return_value={"conversation_id": 2, "job_id": 2, "state": "queued"})
    console.submit_human = Mock(return_value={"job_id": 2, "state": "publishing"})
    console.candidate_diff = Mock(return_value={
        "candidate_commit_oid": "c" * 40, "base_commit_oid": "b" * 40,
        "content": "+ok\n", "offset": 0, "content_bytes": 4, "total_bytes": 4, "encoding": "utf-8",
    })

    response = client.post(f"{API}/conversations", json={"target_id": "1", "instruction": "新增功能"})
    assert response.status_code == 202 and response.json()["conversation_id"] == 7
    sent = client.post(f"{API}/conversations/2/messages", json={
        "instruction": "再检查末页",
        "context": {
            "expected_job_id": 2,
            "expected_candidate_commit_oid": "c" * 40,
            "expected_review_epoch": 1,
        },
    })
    assert sent.status_code == 202
    assert console.send_message.call_args.kwargs == {
        "conversation_id": 2, "instruction": "再检查末页", "expected_job_id": 2,
        "expected_commit_oid": "c" * 40, "expected_review_epoch": 1,
    }
    assert client.post(f"{API}/conversations", json={"target_id": "bad", "instruction": "invalid"}).status_code == 422

    # Changes & human_submit verify job membership in the conversation
    diff = client.get(f"{API}/conversations/2/changes/2:{'c' * 40}/diff")
    assert diff.status_code == 200 and diff.json()["base_label"] == f"base {'b' * 12}"
    assert client.get(f"{API}/conversations/1/changes/2:{'c' * 40}/diff").status_code == 404

    submitted = client.post(
        f"{API}/conversations/2/actions/human_submit",
        json={"payload": {"job_id": 2, "revision": 1, "expected_commit_oid": "c" * 40, "structured_output": {"action": "accept", "reason": "lgtm"}}},
    )
    assert submitted.status_code == 202 and submitted.json()["state"] == "publishing"
    assert console.submit_human.call_args.kwargs == {
        "job_id": 2, "revision": 1, "structured_output": {"action": "accept", "reason": "lgtm"}, "actor": "human",
        "expected_commit_oid": "c" * 40,
    }
    assert client.post(
        f"{API}/conversations/1/actions/human_submit",
        json={"payload": {"job_id": 2, "revision": 1, "structured_output": {"action": "accept", "reason": "lgtm"}}},
    ).status_code == 404
