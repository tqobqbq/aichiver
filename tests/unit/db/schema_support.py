"""Read-only schema inspection helpers shared by DB model tests."""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from aichiver.db.models import Base


PROJECT_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_PATH = PROJECT_ROOT / "migrations" / "versions" / "0001_fresh_schema.py"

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
    "get_url_states",
    "get_urls",
    "human_labels",
    "llm_jobs",
    "post_captures",
    "post_urls",
    "proxy_endpoints",
    "runtime_settings",
    "site_ai_frontend_registrations",
    "site_ai_frontend_release_manifests",
    "site_ai_frontend_release_retentions",
    "site_ai_packages",
    "sweep_state",
    "topic_page_labels",
    "topic_term_candidates",
    "url_blacklist_rules",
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


def fresh_migration_metadata() -> sa.MetaData:
    spec = spec_from_file_location("fresh_schema_contract", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)

    class Recorder:
        def __init__(self) -> None:
            self.metadata = sa.MetaData()

        def execute(self, _statement: object) -> None:
            pass

        def create_table(
            self,
            name: str,
            *items: object,
            **kwargs: object,
        ) -> sa.Table:
            return sa.Table(name, self.metadata, *items, **kwargs)

        def create_index(
            self,
            name: str,
            table_name: str,
            columns: list[object],
            *,
            unique: bool,
            **kwargs: object,
        ) -> sa.Index:
            table = self.metadata.tables[table_name]
            expressions = [
                table.c[column] if isinstance(column, str) else column
                for column in columns
            ]
            index = sa.Index(name, *expressions, unique=unique, **kwargs)
            if index.table is None:
                index._set_parent(table)
            return index

    recorder = Recorder()
    migration.op = recorder
    migration.upgrade()
    return recorder.metadata


__all__ = [
    "EXPECTED_TABLES",
    "MIGRATION_PATH",
    "PROJECT_ROOT",
    "foreign_keys",
    "fresh_migration_metadata",
    "index_columns",
    "postgresql_table_ddl",
    "unique_columns",
]
