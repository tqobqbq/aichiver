from __future__ import annotations

from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from aichiver.api.packages import router
from aichiver.api.deps import db_session
from aichiver.api.packages.dependencies import console_service
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.db.models import ApexDomain, Base, LlmConversation, LlmConversationMessage, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.console.service import SiteAiConsoleService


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
            execution_policy=default_execution_policy, automatic_review=automatic_review,
            resumable=lambda _job: False,
            package_runtime=SimpleNamespace(status_snapshot=lambda: {"runs": []}),
        )
        console = SiteAiConsoleService(layout=None, exports=None, workflow=workflow)
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[db_session] = lambda: db
        app.dependency_overrides[console_service] = lambda: console
        with TestClient(app) as client:
            yield client, db, console, tmp_path
    engine.dispose()


def test_list_is_one_row_per_conversation_and_filters_latest_execution(conversation_client):
    client, _, _, _ = conversation_client
    first = client.get("/api/site-ai/conversations", params={"limit": 1}).json()
    assert [row["conversation_id"] for row in first["items"]] == [1]
    assert first["has_more"] is True
    second = client.get("/api/site-ai/conversations", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert [row["conversation_id"] for row in second["items"]] == [2]
    assert second["has_more"] is False
    scoped = client.get("/api/site-ai/conversations", params={"package_id": 2, "state": "awaiting_review"}).json()
    assert [row["conversation_id"] for row in scoped["items"]] == [2]
    reviews = client.get("/api/site-ai/conversations", params={"scene": "review"}).json()
    assert [row["conversation_id"] for row in reviews["items"]] == [2]
    assert reviews["items"][0]["scene"] == "review"
    mismatch = client.get("/api/site-ai/conversations", params={"package_id": 2, "cursor": first["next_cursor"]})
    assert mismatch.status_code == 400


def test_detail_preserves_messages_and_all_jobs_and_human_review_is_sendable(conversation_client):
    client, _, console, _ = conversation_client
    detail = client.get("/api/site-ai/conversations/1").json()
    assert detail["can_send"] is True
    assert [job["job_id"] for job in detail["jobs"]] == [1, 3]
    assert [message["content"] for message in detail["messages"]] == ["修复分页", "解释刚才的改动"]
    waiting = client.get("/api/site-ai/conversations/2").json()
    assert waiting["can_send"] is True and "modify" in waiting["jobs"][-1]["allowed_actions"]
    console.workflow.automatic_review.return_value = True
    reviewing = client.get("/api/site-ai/conversations/2").json()
    assert reviewing["can_send"] is False
    assert reviewing["busy_reason"]


def test_another_writer_blocks_historical_conversation(conversation_client):
    client, db, _, _ = conversation_client
    db.add(LlmConversation(id=3, title="另一个修改", source="manual"))
    db.add(AuthoringWorkflow(id=4, conversation_id=3, target_package_id=1, operation="repair", state="queued", generation_scene="manual_repair"))
    db.commit()
    payload = client.get("/api/site-ai/conversations/1").json()
    assert payload["can_send"] is False
    assert "#4" in payload["busy_reason"]


def test_user_message_history_is_paginated_without_truncation_or_scope_leaks(conversation_client):
    client, db, _, _ = conversation_client
    for message_id in range(3, 56):
        db.add(LlmConversationMessage(id=message_id, conversation_id=1, job_id=3, content=f"message {message_id}"))
    db.commit()
    detail = client.get("/api/site-ai/conversations/1").json()
    assert [message["id"] for message in detail["messages"]] == list(range(6, 56))
    assert detail["messages_has_more"] is True
    cursor = detail["messages_next_cursor"]
    previous = client.get("/api/site-ai/conversations/1/messages", params={"cursor": cursor}).json()
    assert [message["id"] for message in previous["items"]] == [1, 2, 3, 4, 5]
    assert previous["has_more"] is False
    assert client.get("/api/site-ai/conversations/2/messages", params={"cursor": cursor}).status_code == 400


def test_audit_routes_check_conversation_membership_and_return_real_input(conversation_client):
    client, _, _, root = conversation_client
    session_id = "job-3-authoring-test"
    session = root / session_id
    session.mkdir()
    session.joinpath("session.json").write_text('{"state":"completed"}')
    session.joinpath("events.jsonl").write_text(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "解释完成"}}) + "\n")
    session.joinpath("request-01-01.json").write_text('{"prompt":"actual provider input"}')
    path = f"/api/site-ai/conversations/1/sessions/{session_id}"
    response = client.get(path + "/events")
    assert response.status_code == 200
    assert response.json()["items"][0]["blocks"][0]["text"] == "解释完成"
    actual = client.get(path + "/files/request-01-01.json").json()
    assert json.loads(actual["content"])["prompt"] == "actual provider input"
    assert client.get(path.replace("conversations/1", "conversations/2") + "/events").status_code == 404
    assert client.get(path + "/events", params={"offset": 1}).status_code == 400


def test_posts_forward_explicit_conversation_and_review_identity(conversation_client):
    client, _, console, _ = conversation_client
    console.start_conversation = Mock(return_value={"conversation_id": 7, "job_id": 9, "state": "queued"})
    console.send_message = Mock(return_value={"conversation_id": 2, "job_id": 2, "state": "queued"})
    response = client.post("/api/site-ai/conversations", json={"package_id": 1, "instruction": "新增功能"})
    assert response.status_code == 202 and response.json()["conversation_id"] == 7
    sent = client.post("/api/site-ai/conversations/2/messages", json={
        "instruction": "再检查末页", "expected_job_id": 2,
        "expected_candidate_commit_oid": "c" * 40, "expected_review_epoch": 1,
    })
    assert sent.status_code == 202
    assert console.send_message.call_args.kwargs == {
        "conversation_id": 2, "instruction": "再检查末页", "expected_job_id": 2,
        "expected_commit_oid": "c" * 40, "expected_review_epoch": 1,
    }
    assert client.post("/api/site-ai/conversations", json={"package_id": True, "instruction": "invalid"}).status_code == 422
