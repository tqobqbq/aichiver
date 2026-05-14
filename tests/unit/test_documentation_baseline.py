from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_readme_points_to_doc_hierarchy_and_runtime_entrypoints() -> None:
    readme = _read("README.md")

    assert "docs/current-state-and-architecture-debt.md" in readme
    assert "docs/productization-readiness.md" in readme
    assert "python3 -m webarchiver.main serve" in readme
    assert "alembic upgrade head" in readme
    assert "src/webarchiver/application/" in readme


def test_readme_mentions_topic_profile_and_topic_review() -> None:
    readme = _read("README.md")

    assert "config/topic-profile.json" in readme
    assert "/api/topic-review/queue" in readme


def test_requirements_and_implementation_plan_reference_debt_doc() -> None:
    requirements = _read("docs/requirements-and-framework.md")
    implementation = _read("docs/implementation-plan.md")

    assert "docs/current-state-and-architecture-debt.md" in requirements
    assert "docs/current-state-and-architecture-debt.md" in implementation
    assert "阶段 4：收敛数据模型现实差异" in implementation


def test_schema_doc_distinguishes_target_contract_from_current_coverage() -> None:
    schema = _read("docs/schema.md")

    assert "Alembic 迁移层" in schema
    assert "db/models.py" in schema
    assert "已决策移除" in schema
    assert "script_routes" in schema
    assert "已删除" in schema


def test_schema_doc_documents_generated_script_run_audit_table() -> None:
    schema = _read("docs/schema.md")

    assert "generated_script_runs" in schema
    assert "generated_script_run_benchmarks" in schema
    assert "generated_script_run_prompts" in schema
    assert "generated_script_benchmark_datasets" in schema
    assert "generated_script_benchmark_urls" in schema
    assert "模型 lineage" in schema
    assert "acceptance_status" in schema
    assert "expected_fields" in schema
    assert "至少一个非空 URL" in schema
    assert "site_structure_summary" in schema
    assert "site_structure_expectations" in schema
    assert "benchmark_score_summary" in schema
    assert "site_structure" in schema
    assert "ai_summary" in schema


def test_schema_doc_documents_frontier_decision_audit_table() -> None:
    schema = _read("docs/schema.md")

    assert "frontier_decision_audits" in schema
    assert "decision_kind" in schema
    assert "selected_url_id" in schema
    assert "counts_json" in schema


def test_schema_doc_documents_frontier_lease_table() -> None:
    schema = _read("docs/schema.md")

    assert "frontier_leases" in schema
    assert "lease_token" in schema
    assert "expires_at" in schema
    assert "finished_at" in schema
    assert "lease_expired" in schema


def test_requirements_docs_explain_urls_vs_frontier_state_split() -> None:
    requirements = _read("docs/requirements-and-framework.md")

    assert "urls 表保留 URL 身份与最新抓取摘要" in requirements
    assert "apex_domains 表保留域名健康、冷却和预算状态" in requirements
    assert "topic_frontier_states" in requirements
    assert "不是持久化队列表" in requirements


def test_schema_docs_document_topic_frontier_state_table() -> None:
    schema = _read("docs/schema.md")

    assert "topic_frontier_states" in schema
    assert "单 topic frontier 的持久调度状态表" in schema
    assert "url_id" in schema
    assert "crawl_status" in schema
    assert "priority_score" in schema
    assert "topic_score" in schema
    assert "uncertainty_score" in schema
    assert "suppression_reason" in schema
    assert "retry_after" in schema
    assert "revisit_after" in schema
    assert "selected_count" in schema


def test_architecture_docs_describe_single_topic_frontier_state_flow() -> None:
    architecture = _read("docs/architecture.md")

    assert "单 topic frontier" in architecture
    assert "topic_frontier_states" in architecture
    assert "frontier_leases 和 frontier_decision_audits 是执行证据" in architecture


def test_open_questions_tracks_remaining_structure_decisions() -> None:
    open_questions = _read("docs/open-questions.md")

    assert "script_routes" in open_questions
    assert "ORM" in open_questions
    assert "bootstrap" in open_questions
