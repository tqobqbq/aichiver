from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from webarchiver.db.models import Base


EXPECTED_TABLES = {
    "apex_domains",
    "artifact_files",
    "artifacts",
    "content_type_codes",
    "crawl_jobs",
    "crawl_proxies",
    "crawler_scripts",
    "domain_route_packages",
    "frontier_attempts",
    "frontier_learning_events",
    "frontier_strategy_versions",
    "full_domains",
    "generated_site_crawler_payloads",
    "generated_site_crawlers",
    "get_captures",
    "post_captures",
    "replay_urlkey_capture_index",
    "request_method_codes",
    "route_package_trial_runs",
    "scheme_codes",
    "script_trials",
    "topic_frontier_states",
    "topic_learning_runs",
    "topic_link_edges",
    "topic_page_labels",
    "topic_scorer_versions",
    "topic_term_approvals",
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
        "crawl_job_id",
        "url_id",
        "topic_frontier_state_id",
        "status",
        "selected_priority",
        "selected_topic_score",
        "selected_uncertainty_score",
        "selected_frontier_status",
        "decision_reason",
        "result_json",
        "error_kind",
        "error_message",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
    }.issubset(table.c.keys())


def test_topic_link_edges_are_compact_without_observation_rows() -> None:
    table = Base.metadata.tables["topic_link_edges"]

    assert {
        "source_url_id",
        "target_url_id",
        "observation_count",
        "last_topic_score",
        "max_topic_score",
        "last_scorer_version",
    }.issubset(table.c.keys())
    assert any(constraint.name == "uq_topic_link_edges_source_target" for constraint in table.constraints)


def test_generated_site_crawler_schedule_uses_direct_due_cursor_not_request_queue() -> None:
    table = Base.metadata.tables["generated_site_crawlers"]

    assert {"schedule_json", "schedule_status", "last_scheduled_at", "next_due_at"}.issubset(table.c.keys())
    assert "claim_token_hash" not in table.c
    assert "claimed_by_worker" not in table.c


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
