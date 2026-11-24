from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from aichiver.cli import gate
from aichiver.learning.policy import PolicyError


@pytest.fixture
def planes(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(
        execution="ready", authoring="ready", profile_error=None, policy_error=None, reference_error=None, calls=[],
    )

    @contextmanager
    def sessions():
        yield "db"

    def readiness(db, *, storage, deep):
        state.calls.append((db, storage, deep))
        return {"execution_readiness": {"status": state.execution}}

    def preflight(**paths):
        state.calls.append(paths)
        return {"status": state.authoring}

    def profile(_settings):
        if state.profile_error:
            raise ValueError(state.profile_error)

    def policy():
        if state.policy_error:
            raise PolicyError(state.policy_error)

    def reference(path):
        assert path == "/reference.npz"
        if state.reference_error:
            raise ValueError(state.reference_error)

    monkeypatch.setattr(gate, "SessionLocal", sessions)
    monkeypatch.setattr(gate, "build_artifact_storage", lambda: "storage")
    monkeypatch.setattr(gate, "build_readiness_snapshot", readiness)
    monkeypatch.setattr(gate, "build_site_ai_agent_preflight", preflight)
    monkeypatch.setattr(gate, "load_topic_profile", profile)
    monkeypatch.setattr(gate, "load_topic_learning_policy", policy)
    monkeypatch.setattr(gate, "load_reference_sample", reference)
    monkeypatch.setattr(gate, "get_settings", lambda: SimpleNamespace(
        site_ai_authoring_cgroup_root="/cgroup", site_ai_authoring_run_root="/runs",
        topic_reference_path="/reference.npz",
    ))
    return state


def test_gate_runs_the_deep_audit_and_the_configured_preflight(planes) -> None:
    result = gate.build_productization_gate()

    assert (result["status"], result["degraded"], result["configuration_errors"]) == ("ready", False, {})
    assert planes.calls == [
        ("db", "storage", True),
        {"authoring_cgroup_root": "/cgroup", "run_root": "/runs"},
    ]


def test_only_execution_readiness_gates_the_status(planes) -> None:
    planes.execution = "not_ready"

    assert gate.build_productization_gate()["status"] == "not_ready"


@pytest.mark.parametrize("fault", ["authoring", "profile", "policy", "reference"])
def test_authoring_or_configuration_faults_degrade_without_blocking(planes, fault: str) -> None:
    if fault == "authoring":
        planes.authoring = "not_ready"
    else:
        setattr(planes, f"{fault}_error", "broken")

    result = gate.build_productization_gate()

    assert (result["status"], result["degraded"]) == ("ready", True)
    if fault != "authoring":
        key = {"profile": "topic_profile", "policy": "topic_learning_policy", "reference": "topic_reference_sample"}[fault]
        assert result["configuration_errors"] == {key: "broken"}


def test_gate_allows_omitted_bootstrap_reference_sample(planes, monkeypatch) -> None:
    monkeypatch.setattr(gate, "get_settings", lambda: SimpleNamespace(
        site_ai_authoring_cgroup_root="/cgroup", site_ai_authoring_run_root="/runs",
        topic_reference_path=None,
    ))
    planes.reference_error = "should not be called"
    result = gate.build_productization_gate()
    assert (result["status"], result["degraded"], result["configuration_errors"]) == ("ready", False, {})
