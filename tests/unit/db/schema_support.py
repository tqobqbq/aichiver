"""Read-only schema inspection helpers shared by DB model tests."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from aichiver.db.models import Base

PROJECT_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_PATH = PROJECT_ROOT / "migrations" / "versions" / "0001_fresh_schema.py"

EXPECTED_TABLES = {
    "apex_blacklist",
    "apex_domains",
    "apex_rate_limit_windows",
    "artifact_files",
    "artifacts",
    "content_type_codes",
    "crawl_plans",
    "full_domains",
    "get_captures",
    "get_url_states",
    "get_urls",
    "llm_jobs",
    "post_captures",
    "post_urls",
    "site_ai_authoring_policy",
    "site_ai_packages",
    "sweep_state",
    "topic_page_labels",
    "topic_term_candidates",
    "topic_term_mining_state",
}


def foreign_keys(table_name: str) -> dict[str, tuple[str, str | None]]:
    table = Base.metadata.tables[table_name]
    return {
        foreign_key.parent.name: (foreign_key.target_fullname, foreign_key.ondelete)
        for foreign_key in table.foreign_keys
    }


def index_columns(table_name: str) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in index.columns)
        for index in Base.metadata.tables[table_name].indexes
    }


def unique_columns(table_name: str) -> set[tuple[str, ...]]:
    return {
        tuple(column.name for column in constraint.columns)
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, UniqueConstraint)
    }


def postgresql_table_ddl(table_name: str) -> str:
    table = Base.metadata.tables[table_name]
    return str(CreateTable(table).compile(dialect=postgresql.dialect()))



__all__ = [
    "EXPECTED_TABLES",
    "MIGRATION_PATH",
    "PROJECT_ROOT",
    "foreign_keys",
    "index_columns",
    "postgresql_table_ddl",
    "unique_columns",
]
