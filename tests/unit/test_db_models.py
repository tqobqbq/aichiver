import importlib
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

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
    "crawler_scripts",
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
    "script_trials",
    "site_ai_packages",
    "site_ai_record_views",
    "site_ai_trial_runs",
    "sweep_state",
    "topic_page_labels",
    "topic_term_candidates",
}


def test_final_schema_is_tight_and_has_no_deleted_tables() -> None:
    table_names = set(Base.metadata.tables)

    assert table_names == EXPECTED_TABLES


def test_codebooks_stay_persisted_without_a_replay_projection() -> None:
    for table_name in ("scheme_codes", "content_type_codes"):
        table = Base.metadata.tables[table_name]
        assert {"id", "name", "created_at"}.issubset(table.c.keys())
        assert any(index.name == f"ix_{table_name}_name" for index in table.indexes)

    assert "replay_urlkey_capture_index" not in Base.metadata.tables


def test_direct_frontier_state_tables_have_current_columns_only() -> None:
    assert set(Base.metadata.tables["apex_domains"].c.keys()) == {
        "id",
        "apex_hostname",
        "status",
        "notes_json",
        "seen_http",
        "seen_https",
        "crawl_count",
        "success_count",
        "failure_count",
        "site_ai_generation_attempt_count",
        "route_script_id",
        "created_at",
        "updated_at",
        "is_deleted",
        "deleted_at",
    }


def test_global_apex_rate_limit_table_has_atomic_window_identity() -> None:
    table = Base.metadata.tables["apex_rate_limit_windows"]

    assert set(table.c.keys()) == {
        "apex_hostname",
        "duration_ns",
        "window_started_at",
        "window_ends_at",
        "used_cost",
    }
    assert {column.name for column in table.primary_key.columns} == {
        "apex_hostname",
        "duration_ns",
    }
    assert {constraint.name for constraint in table.constraints} >= {
        "ck_apex_rate_limit_duration_positive",
        "ck_apex_rate_limit_used_cost_nonnegative",
        "ck_apex_rate_limit_window_order",
    }


def test_get_urls_table_carries_the_whole_sweep_frontier_state() -> None:
    table = Base.metadata.tables["get_urls"]

    assert {
        "id",
        "full_domain_id",
        "scheme_code",
        "path",
        "original_url",
        "score",
        "topic_score",
        "uncertainty",
        "suppression_reason",
        "first_seen_at",
        "last_seen_at",
        "last_attempted_at",
        "last_success_at",
        "last_capture_id",
        "last_http_status",
        "last_error_kind",
        "consecutive_failures",
    }.issubset(table.c.keys())
    assert "content_signature" not in table.c
    assert "state" not in table.c
    assert "method_code" not in table.c
    assert "request_body_id" not in table.c
    assert any(index.name == "ix_get_urls_sweep" for index in table.indexes)


def test_crawl_plans_has_no_due_time_index() -> None:
    table = Base.metadata.tables["crawl_plans"]

    assert "ix_crawl_plans_due" not in {index.name for index in table.indexes}
    assert ("status", "next_run_at") not in {
        tuple(column.name for column in index.columns) for index in table.indexes
    }


def test_get_url_scores_have_database_range_constraints() -> None:
    constraints = {
        constraint.name: str(constraint.sqltext)
        for constraint in Base.metadata.tables["get_urls"].constraints
        if constraint.name and hasattr(constraint, "sqltext")
    }

    assert constraints == {
        "ck_get_urls_score_range": "score BETWEEN 0 AND 100",
        "ck_get_urls_topic_score_range": "topic_score BETWEEN 0 AND 100",
        "ck_get_urls_uncertainty_range": "uncertainty BETWEEN 0 AND 100",
    }


def test_site_ai_final_g3_tables_exist() -> None:
    assert set(Base.metadata.tables["site_ai_packages"].c.keys()) == {
        "id",
        "apex_domain_id",
        "script_id",
        "apex_hostname",
        "package_path",
        "package_version",
        "status",
        "staging_run_id",
        "consecutive_successes",
        "rewrite_failures",
        "manifest_json",
        "contract_json",
        "change_plan_json",
        "failure_summary_json",
        "candidate_git_ref",
        "approved_git_commit",
        "production_success_count",
        "review_checkpoint_json",
        "reviewed_at",
        "approved_at",
        "review_note",
        "created_at",
        "updated_at",
    }
    assert set(Base.metadata.tables["site_ai_trial_runs"].c.keys()) == {
        "id",
        "site_package_id",
        "apex_domain_id",
        "script_id",
        "staging_run_id",
        "status",
        "executed_url_count",
        "successful_url_count",
        "failed_url_count",
        "consecutive_successes",
        "rewrite_attempt",
        "acceptance_status",
        "acceptance_reason",
        "review_note",
        "promoted_at",
        "rejected_at",
        "created_at",
        "updated_at",
    }
    assert set(Base.metadata.tables["site_ai_record_views"].c.keys()) == {
        "id",
        "apex_domain_id",
        "site_package_id",
        "script_id",
        "source_url",
        "record_key",
        "record_type",
        "stage",
        "staging_run_id",
        "record_json",
        "artifact_refs_json",
        "created_at",
        "updated_at",
        "is_deleted",
        "deleted_at",
    }


def test_alembic_revision_graph_has_squashed_base_and_current_head() -> None:
    root = Path(__file__).resolve().parents[2]
    versions_dir = root / "migrations" / "versions"
    migration_files = sorted(path.name for path in versions_dir.glob("*.py") if path.name != "__init__.py")
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("path_separator", "os")
    script = ScriptDirectory.from_config(config)

    assert migration_files == [
        "0099_final_schema.py",
        "0100_drop_crawl_plans_due_index.py",
        "0101_site_ai_record_type_identity.py",
        "0102_drop_get_url_content_signature.py",
        "0103_console_tables.py",
        "0104_global_apex_rate_limits.py",
        "0105_remove_replay_index_normalize_multipart.py",
        "0106_unix_json_times.py",
    ]
    assert script.get_heads() == ["0106_unix_json_times"]
    assert script.get_revision("0099_final_schema").down_revision is None
    assert (
        script.get_revision("0100_drop_crawl_plans_due_index").down_revision
        == "0099_final_schema"
    )
    assert (
        script.get_revision("0101_site_ai_record_identity").down_revision
        == "0100_drop_crawl_plans_due_index"
    )
    assert (
        script.get_revision("0102_drop_url_content_signature").down_revision
        == "0101_site_ai_record_identity"
    )
    assert (
        script.get_revision("0103_console_tables").down_revision
        == "0102_drop_url_content_signature"
    )
    assert (
        script.get_revision("0104_global_apex_rate_limits").down_revision
        == "0103_console_tables"
    )
    assert (
        script.get_revision("0105_direct_capture_replay").down_revision
        == "0104_global_apex_rate_limits"
    )
    assert (
        script.get_revision("0106_unix_json_times").down_revision
        == "0105_direct_capture_replay"
    )


def test_due_index_drop_migration_is_idempotent(monkeypatch) -> None:
    migration = importlib.import_module(
        "migrations.versions.0100_drop_crawl_plans_due_index"
    )
    calls: list[tuple[str, str | None, bool]] = []

    monkeypatch.setattr(
        migration.op,
        "drop_index",
        lambda name, *, table_name=None, if_exists=False: calls.append(
            (name, table_name, if_exists)
        ),
    )

    migration.upgrade()

    assert calls == [("ix_crawl_plans_due", "crawl_plans", True)]
