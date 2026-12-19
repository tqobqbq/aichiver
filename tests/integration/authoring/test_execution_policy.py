from copy import deepcopy

from fastapi.testclient import TestClient
from migagent import default_profile
from sqlalchemy import select

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.authoring.execution_policy import (
    ExecutionPolicyRepository,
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
        assert repo.read(reader).configuration.profiles[0].model == default_profile().model
        reader.commit()
        policy.configuration.profiles[0].model = "edited-model"
        policy.configuration.scenes[Scene.INITIAL_GENERATION.value].retry.max_retries = 7
        policy.configuration.concurrency.scopes["authoring"] = 3
        policy.configuration.concurrency.scopes["labeling"] = 7
        repo.save(writer, policy)
        writer.commit()
        latest = repo.read(reader)
        assert latest.configuration.profiles[0].model == "edited-model"
        assert latest.configuration.scenes[Scene.INITIAL_GENERATION.value].retry.max_retries == 7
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
        assert payload["features"]["records"] is True
        cfg = payload["configuration"]
        extras = payload["scene_extras"]
        assert cfg["concurrency"]["scopes"] == {"authoring": 5, "labeling": 5}
        cfg["concurrency"]["scopes"]["authoring"] = 3
        cfg["concurrency"]["scopes"]["labeling"] = 7
        second = default_profile("claude").model_dump(mode="json")
        second["id"] = "backup"
        cfg["profiles"].append(second)
        cfg["scenes"]["initial_generation"]["profiles"] = ["backup", "default"]
        assert "review" not in cfg["scenes"] and not extras
        saved = client.put(
            "/api/site-ai/llm-config/api/config",
            json={"configuration": cfg, "scene_extras": extras},
        )
        assert saved.status_code == 200, saved.text
        assert postgres_session.scalar(select(LlmExecutionPolicy.document)) == {"configuration": cfg, "scene_extras": extras}
        assert client.put("/api/site-ai/llm-config/api/config", json=cfg).status_code == 200
        assert client.get(export_path).json() == {"configuration": cfg, "scene_extras": extras}
        assert client.get("/api/site-ai/llm-config/api/config").json()["configuration"] == cfg
        for group in ("authoring", "labeling"):
            for value in (-1, 1.5, True, "5"):
                invalid_limit = deepcopy(cfg)
                invalid_limit["concurrency"]["scopes"][group] = value
                assert (
                    client.put(
                        "/api/site-ai/llm-config/api/config",
                        json={"configuration": invalid_limit, "scene_extras": extras},
                    ).status_code
                    == 422
                )
        # Every call, repairs included, starts its own native session.
        for scene in Scene:
            invalid_scene = deepcopy(cfg)
            invalid_scene["scenes"][scene.value]["session_mode"] = "resume"
            assert (
                client.put(
                    "/api/site-ai/llm-config/api/config",
                    json={"configuration": invalid_scene, "scene_extras": extras},
                ).status_code
                == 422
            )
        human_discovery = deepcopy(cfg)
        human_discovery["profiles"].append(default_profile("human", id="human").model_dump(mode="json"))
        human_discovery["scenes"]["discovery"]["profiles"] = ["human"]
        rejected = client.put(
            "/api/site-ai/llm-config/api/config",
            json={"configuration": human_discovery, "scene_extras": extras},
        )
        assert rejected.status_code == 422
        assert "human profile 'human' is not allowed" in rejected.text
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


def test_call_editor_saves_prompt_and_policy_together_and_rejects_stale_edits(postgres_session):
    initial = default_execution_policy().model_dump(mode="json")
    postgres_session.add(LlmExecutionPolicy(id=1, document=initial))
    postgres_session.commit()
    app = create_app()
    app.dependency_overrides[db_session] = lambda: postgres_session
    with TestClient(app, headers={"Origin": "http://localhost:8000"}) as client:
        base = "/api/site-ai/llm-config/api"
        rule = initial["configuration"]["scenes"]["discovery"]
        edit = {
            "expected": {"policy": rule, "override": {}},
            "value": {
                "policy": {**rule, "profiles": ["skip"]},
                "override": {"system_editable": {"instructions": "Select a target."}},
            },
        }
        response = client.patch(f"{base}/calls/discovery", json=edit)
        assert response.status_code == 200, response.text
        assert client.patch(f"{base}/calls/discovery", json=edit).status_code == 409
        exported = client.get(f"{base}/config/export").json()
        assert exported["scene_extras"] == initial["scene_extras"]
        assert exported["configuration"]["scenes"]["discovery"]["profiles"] == ["skip"]
        assert exported["configuration"]["calls"]["discovery"]["system_editable"] == edit["value"]["override"]["system_editable"]
