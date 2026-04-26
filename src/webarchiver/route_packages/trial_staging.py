from types import TracebackType
from typing import Any

from sqlalchemy import text

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.db.session import bind_trial_schema, reset_trial_schema


CORE_TRIAL_TABLES = (
    "scheme_codes",
    "request_method_codes",
    "content_type_codes",
    "apex_domains",
    "full_domains",
    "script_trials",
    "urls",
    "get_artifacts",
    "post_artifacts",
    "get_captures",
    "post_captures",
)


class TrialExecutionContext:
    def __init__(self, db: Any, schema_name: str) -> None:
        self._db = db
        self._schema_name = safe_sql_identifier(schema_name)
        self._previous_search_path: str | None = None
        self._trial_schema_token = None

    def __enter__(self) -> "TrialExecutionContext":
        self._previous_search_path = self._db.execute(
            text("SELECT current_setting('search_path')")
        ).scalar_one()
        self._db.execute(text(f"SET LOCAL search_path TO {self._schema_name}"))
        self._trial_schema_token = bind_trial_schema(self._schema_name)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            if self._previous_search_path is None:
                return
            try:
                self._db.execute(
                    text("SELECT set_config('search_path', :search_path, true)"),
                    {"search_path": self._previous_search_path},
                )
            except Exception:
                if exc_type is None:
                    raise
        finally:
            if self._trial_schema_token is not None:
                reset_trial_schema(self._trial_schema_token)


class RoutePackageTrialStaging:
    def schema_name(self, package_id: int, trial_run_id: int) -> str:
        return safe_sql_identifier(f"trial_pkg_{package_id}_run_{trial_run_id}")

    def promoted_schema_name(self, package_id: int, version: int) -> str:
        return safe_sql_identifier(f"pkg_{package_id}_v{version}")

    def artifact_namespace(self, package_id: int, trial_run_id: int) -> str:
        return f"trial-artifacts/{package_id}/{trial_run_id}"

    def create_trial_schema(self, db: Any, schema_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        db.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
        for table_name in CORE_TRIAL_TABLES:
            table = safe_sql_identifier(table_name)
            db.execute(
                text(
                    f"CREATE TABLE IF NOT EXISTS {schema}.{table} "
                    f"(LIKE public.{table} INCLUDING DEFAULTS INCLUDING IDENTITY)"
                )
            )
            self._rebind_trial_primary_key_sequence(db, schema=schema, table=table)

    def grant_trial_schema_access(self, db: Any, *, schema_name: str, role_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        role = safe_sql_identifier(role_name)
        db.execute(text(f"GRANT USAGE, CREATE ON SCHEMA {schema} TO {role}"))
        db.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}"))
        db.execute(text(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {schema} TO {role}"))
        db.execute(
            text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
            )
        )
        db.execute(
            text(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {role}"
            )
        )

    def execution_context(self, db: Any, schema_name: str) -> TrialExecutionContext:
        return TrialExecutionContext(db, schema_name=schema_name)

    def promote_schema(self, db: Any, source_schema: str, target_schema: str) -> None:
        source = safe_sql_identifier(source_schema)
        target = safe_sql_identifier(target_schema)
        db.execute(text(f"ALTER SCHEMA {source} RENAME TO {target}"))

    def drop_schema(self, db: Any, schema_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))

    def _rebind_trial_primary_key_sequence(self, db: Any, *, schema: str, table: str) -> None:
        sequence = safe_sql_identifier(f"{table}_id_seq")
        db.execute(text(f"CREATE SEQUENCE IF NOT EXISTS {schema}.{sequence}"))
        db.execute(text(f"ALTER SEQUENCE {schema}.{sequence} OWNED BY {schema}.{table}.id"))
        db.execute(
            text(
                f"ALTER TABLE {schema}.{table} ALTER COLUMN id SET DEFAULT "
                f"nextval('{schema}.{sequence}'::regclass)"
            )
        )
