from copy import deepcopy

from fastapi.testclient import TestClient
from migagent import default_profile
from sqlalchemy import select

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.authoring.execution_policy import (
    ExecutionPolicyRepository,
    GENERATION_SCENES,
    Scene,
    default_execution_policy,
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
        assert repo.read(reader).configuration.profiles[0].model == "gpt-6.1-sol"
        reader.commit()
        policy.configuration.profiles[0].model = "edited-model"
        policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = "resume"
        policy.configuration.concurrency.scopes["authoring"] = 3
        policy.configuration.concurrency.scopes["labeling"] = 7
        repo.save(writer, policy)
        writer.commit()
        latest = repo.read(reader)
        assert latest.configuration.profiles[0].model == "edited-model"
        assert latest.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode == "resume"
        assert latest.authoring_concurrency == 3
        assert latest.labeling_concurrency == 7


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
        original = client.get("/api/site-ai/llm-config/api/config")
        assert original.status_code == 200
        assert original.headers["cache-control"] == "no-store"
        payload = original.json()
        export_path = "/api/site-ai/llm-config/api/config/export"
        initial = client.get(export_path).json()
        assert len(payload["providers"]) >= 7
        assert set(payload["scenes"]) == {scene.value for scene in Scene}
        assert payload["features"]["records"] is False
        cfg = payload["configuration"]
        extras = payload["scene_extras"]
        assert cfg["concurrency"]["scopes"] == {"authoring": 5, "labeling": 5}
        cfg["concurrency"]["scopes"]["authoring"] = 3
        cfg["concurrency"]["scopes"]["labeling"] = 7
        second = default_profile("claude").model_dump(mode="json")
        second.update(id="backup", name="备用 Claude")
        cfg["profiles"].append(second)
        cfg["scenes"]["initial_generation"].update(
            profiles=["backup", "default"], session_mode="resume"
        )
        cfg["scenes"]["review"]["profiles"] = ["backup", "human"]
        extras["review"]["max_revision_rounds"] = 5
        saved = client.put(
            "/api/site-ai/llm-config/api/config",
            json={"configuration": cfg, "scene_extras": extras},
        )
        assert saved.status_code == 200, saved.text
        assert postgres_session.scalar(select(LlmExecutionPolicy.document)) == {"configuration": cfg, "scene_extras": extras}
        assert client.put("/api/site-ai/llm-config/api/config", json=cfg).status_code == 200
        for bad_extras in ({"unknown": {}}, {"review": {"unknown": "error"}}, {"review": {"max_revision_rounds": -1}}):
            invalid = client.put(
                "/api/site-ai/llm-config/api/config", json={"configuration": cfg, "scene_extras": bad_extras},
            )
            assert invalid.status_code == 422
        assert client.get(export_path).json() == {"configuration": cfg, "scene_extras": extras}
        assert client.get("/api/site-ai/llm-config/api/config").json()["configuration"] == cfg
        for group in ("authoring", "labeling"):
            for value in (0, -1, 1.5, True, "5"):
                invalid_limit = deepcopy(cfg)
                invalid_limit["concurrency"]["scopes"][group] = value
                assert (
                    client.put(
                        "/api/site-ai/llm-config/api/config",
                        json={"configuration": invalid_limit, "scene_extras": extras},
                    ).status_code
                    == 422
                )
        for scene in Scene:
            if scene in GENERATION_SCENES:
                continue
            invalid_scene = deepcopy(cfg)
            invalid_scene["scenes"][scene.value]["session_mode"] = "resume"
            assert (
                client.put(
                    "/api/site-ai/llm-config/api/config",
                    json={"configuration": invalid_scene, "scene_extras": extras},
                ).status_code
                == 422
            )
        assert postgres_session.scalar(select(LlmExecutionPolicy.document))["configuration"]["scenes"][
            "initial_generation"
        ]["profiles"] == ["backup", "default"]
        invalid = deepcopy(cfg)
        invalid["profiles"].pop()
        assert (
            client.put(
                "/api/site-ai/llm-config/api/config",
                json={"configuration": invalid, "scene_extras": extras},
            ).status_code
            == 422
        )
        preview = client.post(
            "/api/site-ai/llm-config/api/preview",
            json={
                "profile": second,
                "request": {
                    "prompt": "hi",
                    "cwd": ".",
                    "output_mode": "text",
                    "session_mode": "resume",
                    "session_id": "s1",
                },
            },
        )
        assert preview.status_code == 200
        assert "--resume" in preview.json()["shell_command"]
        assert client.put("/api/site-ai/llm-config/api/config", json=initial).status_code == 200
        assert client.get(export_path).json() == initial
