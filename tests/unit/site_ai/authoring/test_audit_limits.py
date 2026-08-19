from __future__ import annotations

import inspect
import os
from pathlib import Path
import subprocess
import sys

import pytest

from aichiver.site_ai.authoring.audit import (
    project_sealed_authoring_audit,
)
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    valid_authoring_tool_audit_outcome,
)

from tests.unit.site_ai.authoring.audit_support import (
    _AFTER,
    _BEFORE,
    _BINDING,
    _custom_pair,
    _delta,
    _fixture,
    _tool_event,
)


def test_projector_default_uses_the_shared_authoring_event_transport_bound() -> None:
    default = inspect.signature(project_sealed_authoring_audit).parameters[
        "max_events"
    ].default

    assert default == AUTHORING_TOOL_AUDIT_MAX_EVENTS == 256
def test_projector_enforces_max_events() -> None:
    usage, audit = _fixture()

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
            max_events=2,
        )
        is None
    )


def test_projector_rejects_oversized_counters_before_arithmetic() -> None:
    usage, audit = _fixture()
    usage["attempted_tool_calls"] = 10**100

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


def test_authoring_audit_contract_import_is_runtime_lightweight() -> None:
    source = r"""
import sys
from aichiver.site_ai.authoring.audit import project_sealed_authoring_audit

assert callable(project_sealed_authoring_audit)
for forbidden in (
    "sqlalchemy",
    "aichiver.settings",
    "aichiver.db.session",
    "aichiver.site_ai.authoring.tools.broker.broker",
    "aichiver.site_ai.authoring.generation.workflow_adapter",
):
    assert forbidden not in sys.modules, forbidden
"""
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"

    completed = subprocess.run(
        [sys.executable, "-B", "-c", source],
        cwd=Path(__file__).resolve().parents[4],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_projector_rejects_invalid_host_configuration() -> None:
    usage, audit = _fixture()
    with pytest.raises(ValueError, match="expected_binding"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding="bad binding",
            expected_limit=10,
        )
    with pytest.raises(ValueError, match="expected_limit"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=True,
        )
    with pytest.raises(ValueError, match="expected_limit"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=AUTHORING_TOOL_AUDIT_MAX_EVENTS + 1,
        )
    with pytest.raises(ValueError, match="max_events"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
            max_events=-1,
        )
    with pytest.raises(ValueError, match="max_events"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
            max_events=AUTHORING_TOOL_AUDIT_MAX_EVENTS + 1,
        )
