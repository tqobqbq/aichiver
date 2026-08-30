"""Site-AI workflow coordination model contracts."""

from __future__ import annotations

from sqlalchemy import Enum

from aichiver.db.models import Base
from tests.unit.db.schema_support import foreign_keys, fresh_migration_metadata


def test_llm_jobs_store_only_current_workflow_coordination() -> None:
    table = Base.metadata.tables["llm_jobs"]
    assert set(table.c.keys()) == {
        "id",
        "apex_domain_id",
        "target_package_id",
        "operation",
        "state",
        "review_instruction",
        "candidate_commit_oid",
        "claim_owner",
        "activation_expected_current_package_id",
        "activation_expected_current_commit_oid",
        "claim_epoch",
        "claim_expires_at",
    }
    assert not isinstance(table.c.operation.type, Enum)
    assert not isinstance(table.c.state.type, Enum)
    assert table.c.claim_epoch.nullable is False
    assert str(table.c.claim_epoch.server_default.arg) == "0"
    assert table.c.activation_expected_current_package_id.nullable is True
    assert table.c.activation_expected_current_commit_oid.nullable is True
    candidate_commit_sql = (
        "(state = 0 OR "
        "((state = ANY (ARRAY[1, 2, 3, 4, 8])) = "
        "(candidate_commit_oid IS NOT NULL))) AND "
        "(candidate_commit_oid IS NULL OR candidate_commit_oid <> '')"
    )
    activation_journal_sql = (
        "((state = ANY (ARRAY[3, 4])) = "
        "(activation_expected_current_package_id IS NOT NULL)) AND "
        "((state = ANY (ARRAY[3, 4])) OR "
        "activation_expected_current_commit_oid IS NULL) AND "
        "((NOT (state = ANY (ARRAY[3, 4]))) OR "
        "((operation = 1 AND "
        "activation_expected_current_commit_oid IS NULL) OR "
        "(operation = ANY (ARRAY[2, 3, 4]) AND "
        "activation_expected_current_commit_oid IS NOT NULL))) AND "
        "(activation_expected_current_commit_oid IS NULL OR "
        "activation_expected_current_commit_oid <> '')"
    )
    candidate_commit_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_llm_jobs_candidate_commit_shape"
    )
    activation_journal_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_llm_jobs_activation_journal_shape"
    )
    migration_constraint = next(
        constraint
        for constraint in fresh_migration_metadata().tables["llm_jobs"].constraints
        if constraint.name == "ck_llm_jobs_activation_journal_shape"
    )
    migration_candidate_constraint = next(
        constraint
        for constraint in fresh_migration_metadata().tables["llm_jobs"].constraints
        if constraint.name == "ck_llm_jobs_candidate_commit_shape"
    )
    assert str(candidate_commit_constraint.sqltext) == candidate_commit_sql
    assert str(migration_candidate_constraint.sqltext) == candidate_commit_sql
    assert str(activation_journal_constraint.sqltext) == activation_journal_sql
    assert str(migration_constraint.sqltext) == activation_journal_sql
    assert foreign_keys("llm_jobs") == {
        "apex_domain_id": ("apex_domains.id", "RESTRICT"),
        "target_package_id": ("site_ai_packages.id", "RESTRICT"),
    }
    target_index = next(
        index
        for index in table.indexes
        if index.name == "ix_llm_jobs_target_package_id"
    )
    assert str(target_index.dialect_options["postgresql"]["where"]) == (
        "target_package_id IS NOT NULL"
    )
