from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from webarchiver.db.models import Base


EXPECTED_TABLES = {
    "apex_credentials",
    "apex_domains",
    "apex_sessions",
    "artifact_files",
    "artifacts",
    "content_type_codes",
    "crawler_scripts",
    "domain_route_packages",
    "frontier_attempts",
    "full_domains",
    "get_captures",
    "pending_human_challenges",
    "post_captures",
    "proxy_endpoints",
    "replay_urlkey_capture_index",
    "request_method_codes",
    "route_package_trial_runs",
    "scheme_codes",
    "script_trials",
    "site_ai_packages",
    "site_ai_record_views",
    "site_ai_trial_runs",
    "topic_frontier_states",
    "topic_page_labels",
    "topic_scorer_versions",
    "topic_term_candidates",
    "urls",
}


def test_final_schema_is_tight_and_has_no_deleted_tables() -> None:
    table_names = set(Base.metadata.tables)

    assert table_names == EXPECTED_TABLES


def test_codebooks_and_replay_urlkey_index_stay_persisted() -> None:
    for table_name in ("scheme_codes", "request_method_codes", "content_type_codes"):
        table = Base.metadata.tables[table_name]
        assert {"id", "name", "created_at"}.issubset(table.c.keys())
        assert any(index.name == f"ix_{table_name}_name" for index in table.indexes)

    replay = Base.metadata.tables["replay_urlkey_capture_index"]
    assert {
        "urlkey",
        "capture_kind",
        "capture_id",
        "capture_datetime",
        "url_id",
        "http_status",
        "digest",
        "mime",
    }.issubset(replay.c.keys())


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
        "route_script_id",
        "created_at",
        "updated_at",
        "is_deleted",
        "deleted_at",
    }
    assert set(Base.metadata.tables["topic_frontier_states"].c.keys()) == {
        "id",
        "url_id",
        "topic_score",
        "uncertainty_score",
        "priority_score",
        "score_breakdown_json",
        "crawl_status",
        "suppression_reason",
        "discovered_at",
        "discovery_depth",
        "discovery_source_url_id",
        "discovery_source_capture_kind",
        "discovery_source_capture_id",
        "last_selected_at",
        "selected_count",
        "success_count",
        "failure_count",
        "last_render_mode",
        "last_content_signature",
        "duplicate_cluster_key",
        "metadata_json",
        "created_at",
        "updated_at",
    }


def test_direct_frontier_attempts_keep_only_execution_fact_columns() -> None:
    table = Base.metadata.tables["frontier_attempts"]

    assert {
        "id",
        "url_id",
        "topic_frontier_state_id",
        "status",
        "result_json",
        "error_kind",
        "error_message",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
    }.issubset(table.c.keys())


def test_route_package_trial_runs_keep_only_trial_facts() -> None:
    assert set(Base.metadata.tables["route_package_trial_runs"].c.keys()) == {
        "id",
        "package_id",
        "status",
        "executed_url_count",
        "successful_url_count",
        "failed_url_count",
        "acceptance_status",
        "acceptance_reason",
        "review_note",
        "promoted_at",
        "rejected_at",
        "created_at",
        "updated_at",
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
        "next_review_milestone",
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


def test_alembic_revision_graph_is_squashed_to_final_schema_head() -> None:
    root = Path(__file__).resolve().parents[2]
    versions_dir = root / "migrations" / "versions"
    migration_files = sorted(path.name for path in versions_dir.glob("*.py") if path.name != "__init__.py")
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("path_separator", "os")
    script = ScriptDirectory.from_config(config)

    assert migration_files == ["0099_final_schema.py"]
    assert script.get_heads() == ["0099_final_schema"]
    assert script.get_revision("0099_final_schema").down_revision is None
