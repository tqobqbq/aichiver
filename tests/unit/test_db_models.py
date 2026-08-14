import os
from pathlib import Path
import subprocess
import sys

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Enum, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from webarchiver.artifact_identity import pack_artifact_content_key
from webarchiver.db.enums import (
    ApexDomainStatus,
    CrawlPlanStatus,
    HumanJudgment,
    HumanSubjectKind,
    LlmOperation,
    LlmState,
    ProxyHealth,
    TopicPageLabel,
)
from webarchiver.db.model_base import (
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
)
from webarchiver.db.models import Artifact, Base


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
    "runtime_settings",
    "site_ai_packages",
    "sweep_completions",
    "sweep_state",
    "topic_page_labels",
    "topic_term_candidates",
}

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = PROJECT_ROOT / "migrations" / "versions" / "0001_fresh_schema.py"

EXPECTED_SIGNED_INTEGER_COLUMNS = {
    SignedInt16: {
        "crawl_plans.consecutive_failures",
        "get_captures.http_status",
        "get_urls.consecutive_failures",
        "get_urls.last_http_status",
        "get_urls.score",
        "get_urls.topic_score",
        "get_urls.uncertainty",
        "post_captures.http_status",
        "proxy_endpoints.weight",
        "sweep_state.id",
    },
    SignedInt32: {
        "apex_credentials.apex_domain_id",
        "apex_domains.id",
        "apex_domains.crawl_count",
        "apex_domains.failure_count",
        "apex_domains.pending_site_ai_package_id",
        "apex_domains.site_ai_package_id",
        "apex_domains.success_count",
        "apex_rate_limit_windows.used_cost",
        "apex_sessions.apex_domain_id",
        "apex_sessions.sticky_proxy_id",
        "artifact_files.id",
        "artifacts.file_id",
        "content_type_codes.id",
        "crawl_plans.apex_domain_id",
        "crawl_plans.id",
        "crawl_plans.interval_seconds",
        "full_domains.apex_domain_id",
        "full_domains.id",
        "get_captures.content_type_code",
        "get_captures.proxy_endpoint_id",
        "get_captures.url_id",
        "get_urls.full_domain_id",
        "get_urls.id",
        "human_labels.id",
        "llm_jobs.apex_domain_id",
        "llm_jobs.id",
        "llm_jobs.claim_epoch",
        "llm_jobs.target_package_id",
        "post_captures.content_type_code",
        "post_captures.proxy_endpoint_id",
        "post_captures.url_id",
        "post_urls.full_domain_id",
        "post_urls.id",
        "post_urls.request_content_type_code",
        "proxy_endpoints.id",
        "site_ai_packages.id",
        "sweep_completions.url_id",
        "sweep_state.cursor",
        "sweep_state.round_number",
        "topic_page_labels.id",
        "topic_page_labels.url_id",
        "topic_term_candidates.id",
    },
    SignedInt64: {
        "apex_rate_limit_windows.duration_ns",
        "artifact_files.written_bytes",
        "artifacts.id",
        "artifacts.offset",
        "get_captures.artifact_id",
        "get_captures.id",
        "get_urls.last_capture_id",
        "human_labels.subject_id",
        "post_captures.id",
        "post_captures.request_artifact_id",
        "post_captures.response_artifact_id",
        "proxy_endpoints.failure_count",
        "proxy_endpoints.success_count",
    },
}

EXPECTED_CODED_ENUM_COLUMNS = {
    "apex_domains.status": ApexDomainStatus,
    "crawl_plans.status": CrawlPlanStatus,
    "human_labels.judgment": HumanJudgment,
    "human_labels.subject_kind": HumanSubjectKind,
    "llm_jobs.operation": LlmOperation,
    "llm_jobs.state": LlmState,
    "proxy_endpoints.health": ProxyHealth,
    "topic_page_labels.label": TopicPageLabel,
}

EXPECTED_POSTGRESQL_SERIAL_COLUMNS = {
    "SMALLSERIAL": set(),
    "SERIAL": {
        "apex_domains.id",
        "artifact_files.id",
        "content_type_codes.id",
        "crawl_plans.id",
        "full_domains.id",
        "get_urls.id",
        "human_labels.id",
        "llm_jobs.id",
        "post_urls.id",
        "proxy_endpoints.id",
        "site_ai_packages.id",
        "topic_page_labels.id",
        "topic_term_candidates.id",
    },
    "BIGSERIAL": {
        "artifacts.id",
        "get_captures.id",
        "post_captures.id",
    },
}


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


def _postgresql_table_ddl(table_name: str) -> str:
    table = Base.metadata.tables[table_name]
    return str(CreateTable(table).compile(dialect=postgresql.dialect()))


def test_fresh_schema_contains_no_legacy_package_tables() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert {
        "crawler_scripts",
        "script_trials",
        "site_ai_trial_runs",
        "site_ai_record_views",
    }.isdisjoint(Base.metadata.tables)


def test_integer_aliases_name_the_exact_signed_postgresql_widths() -> None:
    assert SignedInt16 is sa.SmallInteger
    assert SignedInt32 is sa.Integer
    assert SignedInt64 is sa.BigInteger


def test_every_integer_column_has_its_reviewed_signed_width() -> None:
    actual = {integer_type: set() for integer_type in EXPECTED_SIGNED_INTEGER_COLUMNS}

    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if not isinstance(column.type, sa.Integer):
                continue

            integer_type = type(column.type)
            assert integer_type in actual, (
                f"{table.name}.{column.name} uses unreviewed integer type "
                f"{integer_type.__name__}"
            )
            assert not column.type._variant_mapping, (
                f"{table.name}.{column.name} retains a dialect-specific type variant"
            )
            actual[integer_type].add(f"{table.name}.{column.name}")

    assert sum(map(len, actual.values())) == 65
    assert actual == EXPECTED_SIGNED_INTEGER_COLUMNS


def test_coded_enums_are_reviewed_signed_smallints_not_postgresql_enums() -> None:
    actual: dict[str, type] = {}

    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, Enum):
                raise AssertionError(
                    f"{table.name}.{column.name} uses a PostgreSQL enum"
                )
            if isinstance(column.type, SignedInt16Enum):
                actual[f"{table.name}.{column.name}"] = column.type.enum_type
                assert type(column.type.impl) is SignedInt16

    assert actual == EXPECTED_CODED_ENUM_COLUMNS
    assert len(actual) + sum(map(len, EXPECTED_SIGNED_INTEGER_COLUMNS.values())) == 73


def test_integer_foreign_keys_have_the_same_width_as_their_targets() -> None:
    reviewed_types = set(EXPECTED_SIGNED_INTEGER_COLUMNS)

    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            source_type = type(foreign_key.parent.type)
            target_type = type(foreign_key.column.type)
            if source_type not in reviewed_types and target_type not in reviewed_types:
                continue

            relationship = (
                f"{foreign_key.parent.table.name}.{foreign_key.parent.name} -> "
                f"{foreign_key.column.table.name}.{foreign_key.column.name}"
            )
            assert source_type in reviewed_types, relationship
            assert target_type in reviewed_types, relationship
            assert source_type is target_type, relationship


def test_postgresql_uses_the_reviewed_serial_widths_only() -> None:
    serial_types = set(EXPECTED_POSTGRESQL_SERIAL_COLUMNS)
    actual: dict[str, str] = {}

    for table in Base.metadata.sorted_tables:
        for line in _postgresql_table_ddl(table.name).splitlines():
            tokens = line.strip().rstrip(",").split()
            if len(tokens) >= 2 and tokens[1] in serial_types:
                column_name = tokens[0].strip('"')
                actual[f"{table.name}.{column_name}"] = tokens[1]

    expected = {
        column_name: serial_type
        for serial_type, column_names in EXPECTED_POSTGRESQL_SERIAL_COLUMNS.items()
        for column_name in column_names
    }
    assert actual == expected


def test_package_and_apex_models_are_the_minimal_routing_state() -> None:
    package = Base.metadata.tables["site_ai_packages"]
    assert set(package.c.keys()) == {"id", "is_active", "created_at", "updated_at"}
    assert package.c.is_active.nullable is False
    assert str(package.c.is_active.server_default.arg).lower() == "false"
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
    pending_index = next(
        index
        for index in apex.indexes
        if index.name == "ix_apex_domains_pending_site_ai_package_id"
    )
    assert str(pending_index.dialect_options["postgresql"]["where"]) == (
        "pending_site_ai_package_id IS NOT NULL"
    )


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


def test_archive_capture_rows_store_only_finalized_capture_facts() -> None:
    get_capture = Base.metadata.tables["get_captures"]
    assert set(get_capture.c.keys()) == {
        "id",
        "artifact_id",
        "started_at",
        "finished_at",
        "url_id",
        "proxy_endpoint_id",
        "content_type_code",
        "http_status",
        "is_deleted",
        "final_url_override",
    }
    post_capture = Base.metadata.tables["post_captures"]
    assert set(post_capture.c.keys()) == {
        "id",
        "request_artifact_id",
        "response_artifact_id",
        "started_at",
        "finished_at",
        "url_id",
        "proxy_endpoint_id",
        "content_type_code",
        "http_status",
        "is_deleted",
        "final_url_override",
    }
    for table in (get_capture, post_capture):
        assert {"status", "trigger_type", "created_at", "updated_at"}.isdisjoint(
            table.c.keys()
        )


def test_fresh_schema_keeps_only_query_backed_archive_indexes() -> None:
    assert _index_columns("artifacts") == set()
    assert _index_columns("get_urls") == set()
    assert _index_columns("post_urls") == set()
    assert _index_columns("get_captures") == {
        ("url_id",),
        ("artifact_id", "id"),
    }
    assert _index_columns("post_captures") == {
        ("url_id",),
        ("request_artifact_id", "url_id"),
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


def test_url_identity_uses_https_flag_and_binary_path_digest() -> None:
    get_urls = Base.metadata.tables["get_urls"]
    post_urls = Base.metadata.tables["post_urls"]

    assert _unique_columns("get_urls") == {
        ("full_domain_id", "is_https", "path_digest")
    }
    assert _unique_columns("post_urls") == {
        (
            "full_domain_id",
            "is_https",
            "path_digest",
            "request_content_type_code",
        )
    }
    for table in (get_urls, post_urls):
        assert "scheme_code" not in table.c
        assert isinstance(table.c.is_https.type, sa.Boolean)
        assert isinstance(table.c.path_digest.type, sa.LargeBinary)
        assert table.c.path_digest.type.length == 32


def test_artifact_identity_uses_one_native_fixed_width_uuid() -> None:
    table = Base.metadata.tables["artifacts"]
    assert {"size_bytes", "content_hash"}.isdisjoint(table.c.keys())
    assert isinstance(table.c.content_key.type, postgresql.UUID)
    assert table.c.content_key.type.as_uuid is True
    assert _unique_columns("artifacts") == {("content_key",)}


def test_artifact_exposes_read_only_unpacked_identity_properties() -> None:
    digest = bytes.fromhex("00112233445566778899aabbccddeeff")
    artifact = Artifact(
        content_key=pack_artifact_content_key(
            size_bytes=123,
            content_hash=digest,
        ),
        file_id=1,
        offset=0,
    )

    assert artifact.size_bytes == 123
    assert artifact.content_hash == digest[:11]
    with pytest.raises(AttributeError):
        artifact.size_bytes = 456  # type: ignore[misc]
    with pytest.raises(AttributeError):
        artifact.content_hash = b"x" * 11  # type: ignore[misc]


def test_credentials_are_one_mutable_hard_deleted_row_per_apex() -> None:
    credentials = Base.metadata.tables["apex_credentials"]
    assert "id" not in credentials.c
    assert {column.name for column in credentials.primary_key.columns} == {
        "apex_domain_id"
    }
    assert {"deleted_at", "is_deleted"}.isdisjoint(credentials.c.keys())
    assert _unique_columns("apex_credentials") == set()
    assert _index_columns("apex_credentials") == set()

    session = Base.metadata.tables["apex_sessions"]
    assert "id" not in session.c
    assert {column.name for column in session.primary_key.columns} == {
        "apex_domain_id"
    }
    assert _unique_columns("apex_sessions") == set()
    assert not session.indexes


def test_runtime_settings_use_the_natural_key_as_the_primary_key() -> None:
    table = Base.metadata.tables["runtime_settings"]
    assert "id" not in table.c
    assert {column.name for column in table.primary_key.columns} == {"key"}


def test_sweep_completions_are_minimal_durable_markers() -> None:
    table = Base.metadata.tables["sweep_completions"]

    assert set(table.c.keys()) == {"url_id"}
    assert {column.name for column in table.primary_key.columns} == {"url_id"}
    assert table.c.url_id.autoincrement is False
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
    target_index = next(
        index
        for index in table.indexes
        if index.name == "ix_llm_jobs_target_package_id"
    )
    assert str(target_index.dialect_options["postgresql"]["where"]) == (
        "target_package_id IS NOT NULL"
    )


def test_content_type_codebook_and_global_apex_rate_limits_remain_core_schema() -> None:
    content_types = Base.metadata.tables["content_type_codes"]
    assert set(content_types.c.keys()) == {"id", "name"}
    assert _unique_columns("content_type_codes") == {("name",)}
    assert not content_types.indexes

    rate_limits = Base.metadata.tables["apex_rate_limit_windows"]
    assert {column.name for column in rate_limits.primary_key.columns} == {
        "apex_hostname",
        "duration_ns",
    }
    assert {
        constraint.name
        for constraint in rate_limits.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_apex_rate_limit_duration_positive",
        "ck_apex_rate_limit_window_order",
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


def test_alembic_fresh_baseline_compiles_as_postgresql_offline() -> None:
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["WEBARCHIVER_DATABASE_URL"] = (
        "postgresql+psycopg://user:password@localhost/database"
    )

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
    assert "evidence_json JSONB" in completed.stdout
    assert "SMALLSERIAL NOT NULL" not in completed.stdout
    assert "SMALLINT NOT NULL" in completed.stdout
    assert "SERIAL NOT NULL" in completed.stdout
    assert "BIGSERIAL NOT NULL" in completed.stdout
    assert "CREATE TYPE" not in completed.stdout
    assert "trigger_type" not in completed.stdout
    assert "capture_status" not in completed.stdout
    assert "request_bodies" not in completed.stdout
    assert "scheme_codes" not in completed.stdout
    assert "request_artifact_id BIGINT NOT NULL" in completed.stdout
    assert "content_key UUID NOT NULL" in completed.stdout
    assert "is_active BOOLEAN DEFAULT false NOT NULL" in completed.stdout
    assert "WHERE pending_site_ai_package_id IS NOT NULL" in completed.stdout
    assert "WHERE target_package_id IS NOT NULL" in completed.stdout
    assert "crawler_scripts" not in completed.stdout
    assert "route_script_id" not in completed.stdout
    assert "ix_get_urls_sweep" not in completed.stdout
