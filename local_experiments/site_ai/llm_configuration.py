"""Preserve the saved LLM policy through the production configuration API."""

from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.authoring.llm_config import router
from aichiver.authoring.execution_policy import ExecutionPolicy
from aichiver.db.session import build_session_factory


@contextmanager
def stopped_configuration_api(environment):
    """Serve the real configuration route without starting jobs or old packages."""
    engine, sessions = build_session_factory(
        environment["AICHIVER_DATABASE_URL"],
        owner_role=environment["AICHIVER_DATABASE_OWNER_ROLE"],
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/site-ai")
    app.state.resources = SimpleNamespace(session_factory=sessions)
    try:
        with TestClient(app) as client:
            yield client
    finally:
        engine.dispose()


def export_saved_policy(environment):
    with stopped_configuration_api(environment) as client:
        response = client.get("/api/site-ai/llm-config")
        response.raise_for_status()
        return ExecutionPolicy.model_validate(response.json()["policy"]).model_dump(mode="json")


def experiment_policy(saved, *, adapter, model, effort, timeout_seconds):
    """Keep profiles, commands, scene choices and transport; vary the experiment knobs."""
    policy = ExecutionPolicy.model_validate(saved)
    if any(profile.adapter != adapter for profile in policy.profiles):
        raise ValueError("saved profiles contain another CLI adapter; choose its disposition before running")
    for profile in policy.profiles:
        profile.model = model
        profile.effort = effort
        profile.timeout_seconds = timeout_seconds
    return policy.model_dump(mode="json")


def restore_and_verify(client, policy):
    saved = client.request("PUT", "/api/site-ai/llm-config", payload=policy)
    readback = client.request("GET", "/api/site-ai/llm-config")
    if saved["policy"] != policy or readback["policy"] != policy:
        raise RuntimeError("LLM configuration API readback differs from the complete saved policy")
    return readback
