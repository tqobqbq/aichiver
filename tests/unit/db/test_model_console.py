"""Site-AI workflow coordination model contracts."""

from __future__ import annotations

from sqlalchemy import Enum

from aichiver.db.models import Base
from tests.unit.db.schema_support import foreign_keys


def test_authoring_workflows_store_only_current_workflow_coordination() -> None:
    table = Base.metadata.tables["authoring_workflows"]
    assert set(table.c.keys()) == {
        "id",
        "llm_job_id",
        "workflow_checkpoint",
        "validation_feedback",
        "validation_failures",
        "conversation_id",
        "conversation_mode",
        "allow_answer",
        "apex_domain_id",
        "target_package_id",
        "wait_for_apex_id",
        "operation",
        "state",
        "review_instruction",
        "runtime_error",
        "resolution",
        "generation_scene",
        "review_scene",
        "review_rounds",
        "manual_review_required",
        "candidate_commit_oid",
        "base_commit_oid",
        "apex_bindings",
        "activation_expected_current_package_id",
        "activation_expected_current_commit_oid",
        "claim_epoch",
    }
    assert not isinstance(table.c.operation.type, Enum)
    assert table.c.workflow_checkpoint.nullable
    assert {"migagent_wf_runs", "llm_scheduler_state"}.isdisjoint(Base.metadata.tables)
    assert not isinstance(table.c.state.type, Enum)
    assert table.c.apex_domain_id.nullable is True
    assert table.c.claim_epoch.nullable is False
    assert table.c.conversation_id.nullable is False
    assert str(table.c.claim_epoch.server_default.arg) == "0"
    assert table.c.activation_expected_current_package_id.nullable is True
    assert table.c.activation_expected_current_commit_oid.nullable is True
    assert table.c.apex_bindings.nullable is True
    assert foreign_keys("authoring_workflows") == {}
    # Apex and package row locks admit one unfinished writer each.
    assert {index.name: index.unique for index in table.indexes} == {
        "ix_authoring_workflows_apex_domain_id": False,
        "ix_authoring_workflows_conversation_id_id": False,
        "ix_authoring_workflows_target_package_id": False,
        "uq_authoring_workflows_apex_workflow": True,
        "uq_authoring_workflows_package_writer": True,
    }
    target_index = next(
        index
        for index in table.indexes
        if index.name == "ix_authoring_workflows_target_package_id"
    )
    assert str(target_index.dialect_options["postgresql"]["where"]) == (
        "target_package_id IS NOT NULL"
    )
