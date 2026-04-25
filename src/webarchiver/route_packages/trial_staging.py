import re
from types import TracebackType
from typing import Any

from sqlalchemy import text

from webarchiver.db.session import bind_trial_schema, reset_trial_schema


CORE_TRIAL_TABLES = (
    "apex_domains",
    "full_domains",
    "urls",
    "get_artifacts",
    "post_artifacts",
    "get_captures",
    "post_captures",
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_identifier(value: str) -> str:
    if not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"Unsafe SQL identifier: {value!r}")
    return value


class TrialExecutionContext:
    def __init__(self, db: Any, schema_name: str) -> None:
        self._db = db
        self._schema_name = _safe_identifier(schema_name)
        self._previous_search_path: str | None = None
        self._trial_schema_token = None

    def __enter__(self) -> "TrialExecutionContext":
        self._previous_search_path = self._db.execute(
            text("SELECT current_setting('search_path')")
        ).scalar_one()
        self._db.execute(text(f"SET LOCAL search_path TO {self._schema_name}, public"))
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
        return _safe_identifier(f"trial_pkg_{package_id}_run_{trial_run_id}")

    def promoted_schema_name(self, package_id: int, version: int) -> str:
        return _safe_identifier(f"pkg_{package_id}_v{version}")

    def artifact_namespace(self, package_id: int, trial_run_id: int) -> str:
        return f"trial-artifacts/{package_id}/{trial_run_id}"

    def create_trial_schema(self, db: Any, schema_name: str) -> None:
        schema = _safe_identifier(schema_name)
        db.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
        for table_name in CORE_TRIAL_TABLES:
            table = _safe_identifier(table_name)
            db.execute(
                text(
                    f"CREATE TABLE IF NOT EXISTS {schema}.{table} "
                    f"(LIKE public.{table} INCLUDING DEFAULTS INCLUDING IDENTITY)"
                )
            )

    def execution_context(self, db: Any, schema_name: str) -> TrialExecutionContext:
        return TrialExecutionContext(db, schema_name=schema_name)

    def promote_schema(self, db: Any, source_schema: str, target_schema: str) -> None:
        source = _safe_identifier(source_schema)
        target = _safe_identifier(target_schema)
        db.execute(text(f"ALTER SCHEMA {source} RENAME TO {target}"))

    def drop_schema(self, db: Any, schema_name: str) -> None:
        schema = _safe_identifier(schema_name)
        db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
