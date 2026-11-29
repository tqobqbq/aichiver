"""The real PostgreSQL transaction boundary for interactive package conversations."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import func, select, text

from aichiver.authoring.state import WorkflowNotFound
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import AuthoringWorkflow, LlmConversation, LlmConversationMessage, SiteAiPackage
from aichiver.packages.deletion import delete_package_facts

API = "/api/site-ai/llm-config/conversations/api"


def test_new_continue_and_busy_requests_keep_one_conversation_without_a_queue(api):
    client, db, _console = api
    response = client.post(f"{API}/conversations", json={
        "target_id": "1", "instruction": "解释分页的工作方式",
    })
    assert response.status_code == 202
    first = response.json()
    conversation_id, first_job_id = first["conversation_id"], first["job_id"]
    job = db.get(AuthoringWorkflow, first_job_id)
    assert job.conversation_mode == "new" and job.allow_answer is True
    assert job.apex_domain_id is None

    detail = client.get(f"{API}/conversations/{conversation_id}").json()
    assert detail["composer"]["can_send"] is False
    assert [message["content"] for message in detail["messages"]] == ["解释分页的工作方式"]
    for endpoint, payload in (
        (f"{API}/conversations/{conversation_id}/messages", {
            "instruction": "不要排队这条消息", "context": {"expected_job_id": first_job_id},
        }),
        (f"{API}/conversations", {"target_id": "1", "instruction": "另开一个对话"}),
    ):
        assert client.post(endpoint, json=payload).status_code == 409
    assert db.scalar(select(func.count()).select_from(LlmConversationMessage)) == 1
    assert db.scalar(select(func.count()).select_from(LlmConversation)) == 1

    job.state = "succeeded"
    db.commit()
    response = client.post(f"{API}/conversations/{conversation_id}/messages", json={
        "instruction": "接着说明末页处理", "context": {"expected_job_id": first_job_id},
    })
    assert response.status_code == 202
    second = response.json()
    assert second["conversation_id"] == conversation_id
    assert second["job_id"] != first_job_id
    assert db.get(AuthoringWorkflow, second["job_id"]).conversation_mode == "resume"
    detail = client.get(f"{API}/conversations/{conversation_id}").json()
    assert len(detail["execution_sections"]) == 2
    assert [row["content"] for row in detail["messages"]] == ["解释分页的工作方式", "接着说明末页处理"]
    scoped = client.get(f"{API}/conversations", params={"package_id": "1"}).json()
    assert [row["id"] for row in scoped["items"]] == [str(conversation_id)]
    assert client.get(f"{API}/conversations", params={"package_id": "0"}).json()["items"] == []


def test_a_review_reply_keeps_the_candidate_and_rejects_stale_identity(api):
    client, db, _console = api
    started = client.post(f"{API}/conversations", json={
        "target_id": "1", "instruction": "改进分页",
    }).json()
    job = db.get(AuthoringWorkflow, started["job_id"])
    job.state = "awaiting_review"
    job.candidate_commit_oid = db.get(SiteAiPackage, 1).current_commit_oid
    job.claim_epoch = 1
    db.commit()
    candidate = job.candidate_commit_oid
    endpoint = f"{API}/conversations/{started['conversation_id']}/messages"
    payload = {
        "instruction": "先解释改动，不要发布",
        "context": {
            "expected_job_id": job.id,
            "expected_candidate_commit_oid": candidate,
            "expected_review_epoch": 2,
        },
    }
    assert client.post(endpoint, json=payload).status_code == 409
    assert db.scalar(select(func.count()).select_from(LlmConversationMessage)) == 1
    valid_payload = {
        "instruction": payload["instruction"],
        "context": {**payload["context"], "expected_review_epoch": 1},
    }
    response = client.post(endpoint, json=valid_payload)
    assert response.status_code == 202
    assert response.json()["job_id"] == started["job_id"]
    db.expire_all()
    job = db.get(AuthoringWorkflow, started["job_id"])
    assert job.state == "generating"
    assert job.candidate_commit_oid == candidate
    assert job.conversation_mode == "resume" and job.allow_answer is True
    assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 1
    assert db.scalar(select(func.count()).select_from(LlmConversationMessage)) == 2


def test_package_deletion_and_continue_take_locks_without_a_deadlock(api, postgres_session_factory, monkeypatch):
    client, db, _console = api
    first = client.post(f"{API}/conversations", json={
        "target_id": "1", "instruction": "解释分页",
    }).json()
    db.get(AuthoringWorkflow, first["job_id"]).state = "succeeded"
    db.commit()
    package_locked, continue_requested = Event(), Event()
    original_get = AuthoringJobRepository._get

    def coordinate_package_lock(store, model, row_id, label, *, lock=False):
        if model is SiteAiPackage and lock:
            continue_requested.set()
        return original_get(store, model, row_id, label, lock=lock)

    monkeypatch.setattr(AuthoringJobRepository, "_get", coordinate_package_lock)

    def remove():
        with postgres_session_factory() as session:
            session.execute(text("SET LOCAL lock_timeout = '3s'"))
            session.scalar(select(SiteAiPackage).where(SiteAiPackage.id == 1).with_for_update())
            package_locked.set()
            assert continue_requested.wait(timeout=5)
            deleted = delete_package_facts(session, 1)
            session.commit()
            return deleted

    def continue_chat():
        assert package_locked.wait(timeout=5)
        with postgres_session_factory() as session:
            session.execute(text("SET LOCAL lock_timeout = '3s'"))
            try:
                AuthoringJobRepository(session).continue_conversation(
                    first["conversation_id"], instruction="继续解释", expected_job_id=first["job_id"],
                )
            except WorkflowNotFound:
                return "package_deleted"
            raise AssertionError("continue must not recreate a deleted package")

    with ThreadPoolExecutor(max_workers=2) as workers:
        deleting = workers.submit(remove)
        continuing = workers.submit(continue_chat)
        assert deleting.result(timeout=10) == (first["job_id"],)
        assert continuing.result(timeout=10) == "package_deleted"

    db.expire_all()
    assert db.get(SiteAiPackage, 1) is None
    assert db.get(LlmConversation, first["conversation_id"]) is None
