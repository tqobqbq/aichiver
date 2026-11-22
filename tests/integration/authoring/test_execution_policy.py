from copy import deepcopy

from fastapi.testclient import TestClient
from sqlalchemy import select

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.authoring.execution_policy import (
    ExecutionPolicyRepository,
    GENERATION_SCENES,
    Scene,
    default_execution_policy,
    default_profile,
)
from aichiver.db.models import LlmExecutionPolicy


def test_saved_policy_is_visible_to_another_session_without_restarting(
    postgres_session_factory,
):
    policy = default_execution_policy()
    with postgres_session_factory() as db:
        db.add(LlmExecutionPolicy(id=1, document=policy.model_dump(mode="json")))
        db.commit()
    with postgres_session_factory() as writer, postgres_session_factory() as reader:
        repo = ExecutionPolicyRepository()
        assert repo.read(reader).profiles[0].model == "gpt-6.1-sol"
        reader.commit()
        policy.profiles[0].model = "edited-model"
        policy.scenes[Scene.INITIAL_GENERATION].session_mode = "resume"
        policy.concurrency.authoring = 3
        policy.concurrency.labeling = 7
        repo.save(writer, policy)
        writer.commit()
        latest = repo.read(reader)
        assert latest.profiles[0].model == "edited-model"
        assert latest.scenes[Scene.INITIAL_GENERATION].session_mode == "resume"
        assert latest.concurrency.authoring == 3
        assert latest.concurrency.labeling == 7


def test_configuration_api_persists_order_and_rejects_dangling_references(
    postgres_session,
):
    policy = default_execution_policy()
    postgres_session.add(
        LlmExecutionPolicy(id=1, document=policy.model_dump(mode="json"))
    )
    postgres_session.commit()
    app = create_app()
    app.dependency_overrides[db_session] = lambda: postgres_session
    with TestClient(app, headers={"Origin": "http://localhost:8000"}) as client:
        original = client.get("/api/site-ai/llm-config")
        assert original.status_code == 200
        assert original.headers["cache-control"] == "no-store"
        payload = original.json()
        assert len(payload["cli_types"]) == 2
        assert payload["scenes"] == [
            {"id": scene.value, "label": item["label"], "generation": scene in GENERATION_SCENES}
            for scene, item in zip(Scene, payload["scenes"], strict=True)
        ]
        assert all(cli["efforts"] == ["low", "medium", "high", "xhigh", "max", "ultra"] for cli in payload["cli_types"])
        policy = payload["policy"]
        assert policy["concurrency"] == {"authoring": 5, "labeling": 5}
        policy["concurrency"] = {"authoring": 3, "labeling": 7}
        second = default_profile("claude").model_dump(mode="json")
        second.update(id="backup", name="备用 Claude", effort="ultra")
        policy["profiles"].append(second)
        policy["scenes"]["initial_generation"].update(
            profiles=["backup", "default"], session_mode="resume", review_mode="llm"
        )
        saved = client.put("/api/site-ai/llm-config", json=policy)
        assert saved.status_code == 200
        assert client.get("/api/site-ai/llm-config").json()["policy"] == policy
        for group in ("authoring", "labeling"):
            for value in (0, -1, 1.5, True, "5"):
                invalid_limit = deepcopy(policy)
                invalid_limit["concurrency"][group] = value
                assert client.put("/api/site-ai/llm-config", json=invalid_limit).status_code == 422
        for scene in Scene:
            if scene in GENERATION_SCENES:
                continue
            for key, value in (("session_mode", "resume"), ("review_mode", "llm")):
                invalid_scene = deepcopy(policy)
                invalid_scene["scenes"][scene.value][key] = value
                assert client.put("/api/site-ai/llm-config", json=invalid_scene).status_code == 422
        assert client.get("/api/site-ai/llm-config").json()["policy"] == policy
        assert postgres_session.scalar(select(LlmExecutionPolicy.document))["scenes"][
            "initial_generation"
        ]["profiles"] == ["backup", "default"]
        invalid = deepcopy(policy)
        invalid["profiles"].pop()
        assert client.put("/api/site-ai/llm-config", json=invalid).status_code == 422
        assert client.get("/api/site-ai/llm-config").json()["policy"] == policy
        command = {key: second[key] for key in ("adapter", "command", "model", "effort", "extra_args")}
        preview = client.post("/api/site-ai/llm-config/preview", json=command)
        assert preview.status_code == 200
        assert "--resume" not in preview.json()["new"]
        assert "--resume" in preview.json()["resume"]
