import os
from pathlib import Path
import subprocess
import sys

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Enum, UniqueConstraint

from webarchiver.db.models import Base


EXPECTED_TABLES = {
    "apex_credentials",
    "apex_domains",
    "apex_rate_limit_windows",
    "apex_sessions",
    "artifact_files",
    "artifacts",
    "content_type_codes",
    "crawl_plans",
    "full_domains",
    "get_captures",
    "get_urls",
    "human_labels",
    "llm_jobs",
    "post_captures",
    "post_urls",
    "proxy_endpoints",
    "request_bodies",
    "runtime_settings",
    "scheme_codes",
    "site_ai_packages",
    "sweep_completions",
    "sweep_state",
    "topic_page_labels",
    "topic_term_candidates",
}

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = PROJECT_ROOT / "migrations" / "versions" / "0001_fresh_schema.py"


def _alembic_config(*, connection: sa.Connection | None = None) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option(
        "script_location",
        str(PROJECT_ROOT / "migrations"),
    )
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def _foreign_keys(table_name: str) -> dict[str, tuple[str, str | None]]:
    table = Base.metadata.tables[table_name]
    return {
        foreign_key.parent.name: (foreign_key.target_fullname, foreign_key.ondelete)
        for foreign_key in table.foreign_keys
    }


def _index_columns(table_name: str) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in index.columns)
        for index in Base.metadata.tables[table_name].indexes
    }


def _unique_columns(table_name: str) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in constraint.columns)
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, UniqueConstraint)
    }


def test_fresh_schema_contains_no_legacy_package_tables() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert {
        "crawler_scripts",
        "script_trials",
        "site_ai_trial_runs",
        "site_ai_record_views",
    }.isdisjoint(Base.metadata.tables)


def test_package_and_apex_models_are_the_minimal_routing_state() -> None:
    package = Base.metadata.tables["site_ai_packages"]
    assert set(package.c.keys()) == {"id", "status", "created_at", "updated_at"}
    assert package.c.status.nullable is False
    assert str(package.c.status.server_default.arg) == "'updating'"
    assert not [
        constraint
        for constraint in package.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    assert not package.indexes

    apex = Base.metadata.tables["apex_domains"]
    assert {
        "site_ai_package_id",
        "pending_site_ai_package_id",
        "site_ai_package_waiting",
    }.issubset(apex.c.keys())
    assert {"route_script_id", "site_ai_generation_attempt_count"}.isdisjoint(
        apex.c.keys()
    )
    assert apex.c.site_ai_package_id.nullable is False
    assert str(apex.c.site_ai_package_id.server_default.arg) == "0"
    assert apex.c.pending_site_ai_package_id.nullable is True
    assert apex.c.site_ai_package_waiting.nullable is False
    assert str(apex.c.site_ai_package_waiting.server_default.arg).lower() == "false"
    assert _foreign_keys("apex_domains") == {
        "site_ai_package_id": ("site_ai_packages.id", "RESTRICT"),
        "pending_site_ai_package_id": ("site_ai_packages.id", "RESTRICT"),
    }
    indexed_columns = _index_columns("apex_domains")
    assert ("site_ai_package_id",) in indexed_columns
    assert ("pending_site_ai_package_id",) in indexed_columns
    assert ("apex_hostname",) not in indexed_columns


def test_crawl_plan_identity_belongs_to_apex() -> None:
    table = Base.metadata.tables["crawl_plans"]
    assert "apex_domain_id" in table.c
    assert "route_script_id" not in table.c
    assert _foreign_keys("crawl_plans") == {
        "apex_domain_id": ("apex_domains.id", "RESTRICT")
    }
    unique_columns = _unique_columns("crawl_plans")
    assert unique_columns == {("apex_domain_id", "entrypoint")}
    assert ("status", "next_run_at") not in {
        tuple(column.name for column in index.columns) for index in table.indexes
    }


def test_archive_captures_do_not_store_script_provenance() -> None:
    for table_name in ("get_captures", "post_captures"):
        columns = Base.metadata.tables[table_name].c
        assert "script_id" not in columns
        assert "artifact_processor_script_id" not in columns
        assert "package_id" not in columns


def test_fresh_schema_keeps_only_query_backed_archive_indexes() -> None:
    assert _index_columns("artifacts") == {("file_id", "offset")}
    assert _index_columns("get_urls") == set()
    assert _index_columns("post_urls") == set()
    assert _index_columns("get_captures") == {
        ("url_id",),
        ("artifact_id", "id"),
    }
    assert _index_columns("post_captures") == {
        ("url_id",),
        ("request_body_id", "url_id"),
        ("response_artifact_id", "id"),
    }
    assert ("subdomain",) not in _index_columns("full_domains")
    assert _index_columns("topic_term_candidates") == set()


def test_get_url_scores_are_business_invariants_not_database_checks() -> None:
    table = Base.metadata.tables["get_urls"]
    assert not [
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    ]


def test_credentials_are_one_mutable_hard_deleted_row_per_apex() -> None:
    table = Base.metadata.tables["apex_credentials"]
    assert {"deleted_at", "is_deleted"}.isdisjoint(table.c.keys())
    assert _unique_columns("apex_credentials") == {("apex_domain_id",)}
    assert _index_columns("apex_credentials") == set()

    session = Base.metadata.tables["apex_sessions"]
    assert _unique_columns("apex_sessions") == {("apex_domain_id",)}
    assert not session.indexes


def test_sweep_completions_are_minimal_durable_markers() -> None:
    table = Base.metadata.tables["sweep_completions"]

    assert set(table.c.keys()) == {"round_number", "url_id", "kind"}
    assert {column.name for column in table.primary_key.columns} == {
        "round_number",
        "url_id",
    }
    assert all(column.nullable is False for column in table.c)
    assert not table.foreign_keys
    assert not table.indexes
    assert not [
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    ]


def test_llm_jobs_store_only_current_workflow_coordination() -> None:
    table = Base.metadata.tables["llm_jobs"]
    assert set(table.c.keys()) == {
        "id",
        "apex_domain_id",
        "target_package_id",
        "operation",
        "state",
        "review_instruction",
        "candidate_digest",
        "claim_owner",
        "claim_epoch",
        "claim_expires_at",
        "created_at",
        "updated_at",
    }
    assert not isinstance(table.c.operation.type, Enum)
    assert not isinstance(table.c.state.type, Enum)
    assert table.c.claim_epoch.nullable is False
    assert str(table.c.claim_epoch.server_default.arg) == "0"
    assert _foreign_keys("llm_jobs") == {
        "apex_domain_id": ("apex_domains.id", "RESTRICT"),
        "target_package_id": ("site_ai_packages.id", "RESTRICT"),
    }


def test_codebooks_and_global_apex_rate_limits_remain_core_schema() -> None:
    for table_name in ("scheme_codes", "content_type_codes"):
        table = Base.metadata.tables[table_name]
        assert {"id", "name", "created_at"}.issubset(table.c.keys())
        assert any(index.name == f"ix_{table_name}_name" for index in table.indexes)

    rate_limits = Base.metadata.tables["apex_rate_limit_windows"]
    assert {column.name for column in rate_limits.primary_key.columns} == {
        "apex_hostname",
        "duration_ns",
    }
    assert not rate_limits.indexes


def test_alembic_has_one_fresh_baseline() -> None:
    versions_dir = PROJECT_ROOT / "migrations" / "versions"
    files = sorted(
        path.name for path in versions_dir.glob("*.py") if path.name != "__init__.py"
    )
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("path_separator", "os")
    scripts = ScriptDirectory.from_config(config)

    assert files == ["0001_fresh_schema.py"]
    assert scripts.get_heads() == ["0001_fresh_schema"]
    assert scripts.get_revision("0001_fresh_schema").down_revision is None


def test_alembic_baseline_is_a_frozen_explicit_snapshot() -> None:
    source = MIGRATION_PATH.read_text(encoding="utf-8")

    assert source.count("op.create_table(") == len(EXPECTED_TABLES)
    assert "op.create_index(" in source
    assert "Base.metadata" not in source
    assert "create_all" not in source
    assert "checkfirst" not in source
    assert "def downgrade" not in source


@pytest.mark.parametrize(
    ("database_url", "dialect_fragments"),
    [
        pytest.param(
            "sqlite+pysqlite:///:memory:",
            ("PRIMARY KEY AUTOINCREMENT", "DEFAULT CURRENT_TIMESTAMP"),
            id="sqlite",
        ),
        pytest.param(
            "postgresql+psycopg://user:password@localhost/database",
            (
                "evidence_json JSONB",
                "CREATE TYPE trigger_type AS ENUM",
                "CREATE TYPE capture_status AS ENUM",
            ),
            id="postgresql",
        ),
    ],
)
def test_alembic_fresh_baseline_compiles_offline_without_pythonpath(
    database_url: str,
    dialect_fragments: tuple[str, ...],
) -> None:
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["WEBARCHIVER_DATABASE_URL"] = database_url

    completed = subprocess.run(
        (
            sys.executable,
            "-I",
            "-m",
            "alembic",
            "-c",
            "alembic.ini",
            "upgrade",
            "head",
            "--sql",
        ),
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "CREATE TABLE site_ai_packages" in completed.stdout
    assert "pending_site_ai_package_id" in completed.stdout
    assert "CREATE INDEX ix_get_captures_artifact_id_id" in completed.stdout
    assert "CREATE INDEX ix_post_captures_response_artifact_id_id" in completed.stdout
    assert all(fragment in completed.stdout for fragment in dialect_fragments)
    assert completed.stdout.count("CREATE TYPE trigger_type AS ENUM") == (
        1 if database_url.startswith("postgresql") else 0
    )
    assert completed.stdout.count("CREATE TYPE capture_status AS ENUM") == (
        1 if database_url.startswith("postgresql") else 0
    )
    assert "crawler_scripts" not in completed.stdout
    assert "route_script_id" not in completed.stdout
    assert "ix_get_urls_sweep" not in completed.stdout


def test_fresh_baseline_has_no_sqlite_orm_drift() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.connect() as connection:
            command.upgrade(_alembic_config(connection=connection), "head")
            context = MigrationContext.configure(
                connection,
                opts={"compare_type": True, "compare_server_default": True},
            )

            assert compare_metadata(context, Base.metadata) == []
    finally:
        engine.dispose()


def test_fresh_baseline_rejects_a_partially_created_database() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text("CREATE TABLE site_ai_packages (id INTEGER PRIMARY KEY)")
            )

        with engine.connect() as connection:
            with pytest.raises(sa.exc.OperationalError, match="site_ai_packages"):
                command.upgrade(_alembic_config(connection=connection), "head")

            inspector = sa.inspect(connection)
            assert not inspector.has_table("alembic_version")
            assert "get_urls" not in inspector.get_table_names()
    finally:
        engine.dispose()
