from collections.abc import Callable
import logging
from types import TracebackType
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.db.model_base import TrialAwareSession
from webarchiver.db.session import (
    bind_trial_schema,
    configure_trial_session,
    reset_trial_schema,
)
from webarchiver.storage.factory import remove_trial_artifact_storage


logger = logging.getLogger(__name__)
_PENDING_ARTIFACT_CLEANUP_KEY = "webarchiver_pending_trial_artifact_cleanup"
_ARTIFACT_CLEANUP_LISTENERS_KEY = "webarchiver_trial_artifact_cleanup_listeners"


CORE_TRIAL_TABLES = (
    "scheme_codes",
    "content_type_codes",
    "apex_domains",
    "full_domains",
    "script_trials",
    "artifact_files",
    "artifacts",
    "request_bodies",
    "get_urls",
    "post_urls",
    "get_captures",
    "post_captures",
    "site_ai_record_views",
)


SessionFactory = Callable[[Any], Any]


class TrialSessionSettlementError(SQLAlchemyError):
    """An isolated trial session operation could not be proven settled."""

    def __init__(self, operation: str, cause: BaseException) -> None:
        self.operation = operation
        self.settlement_cause = cause
        super().__init__(f"isolated trial session {operation} failed")
        self.__cause__ = cause
        self.__suppress_context__ = True


def _caller_engine(db: Any) -> Any:
    get_bind = getattr(db, "get_bind", None)
    if not callable(get_bind):
        raise TypeError("trial staging requires a SQLAlchemy session")
    bind = get_bind()
    if bind is None:
        raise RuntimeError("trial staging session is not bound")
    return getattr(bind, "engine", bind)


def _management_session(db: Any) -> Session:
    return Session(bind=_caller_engine(db), autoflush=False, expire_on_commit=False)


def _trial_session(db: Any) -> TrialAwareSession:
    return TrialAwareSession(bind=_caller_engine(db), autoflush=False, expire_on_commit=False)


def _schedule_trial_artifact_cleanup(db: Session, schema_name: str) -> None:
    schema = safe_sql_identifier(schema_name)
    pending = db.info.setdefault(_PENDING_ARTIFACT_CLEANUP_KEY, set())
    pending.add(schema)
    if db.info.get(_ARTIFACT_CLEANUP_LISTENERS_KEY):
        return
    event.listen(db, "after_commit", _remove_committed_trial_artifacts)
    event.listen(db, "after_rollback", _cancel_rolled_back_trial_artifact_cleanup)
    event.listen(db, "after_transaction_end", _discard_unsettled_trial_artifact_cleanup)
    db.info[_ARTIFACT_CLEANUP_LISTENERS_KEY] = True


def _remove_committed_trial_artifacts(db: Session) -> None:
    if db.in_nested_transaction():
        return
    schemas = tuple(sorted(db.info.pop(_PENDING_ARTIFACT_CLEANUP_KEY, set())))
    for schema in schemas:
        try:
            remove_trial_artifact_storage(schema)
        except Exception:
            logger.exception("Failed to remove committed trial artifact storage for %s", schema)


def _cancel_rolled_back_trial_artifact_cleanup(db: Session) -> None:
    # A SAVEPOINT rollback may invalidate only part of the queued cleanup.
    # Discarding the whole batch can leave an orphan, while retaining it can
    # delete storage whose schema drop was rolled back.
    db.info.pop(_PENDING_ARTIFACT_CLEANUP_KEY, None)


def _discard_unsettled_trial_artifact_cleanup(
    db: Session,
    transaction: object,
) -> None:
    if getattr(transaction, "parent", None) is None:
        db.info.pop(_PENDING_ARTIFACT_CLEANUP_KEY, None)


class TrialExecutionContext:
    def __init__(
        self,
        db: Any,
        schema_name: str,
        *,
        trial_session_factory: SessionFactory = _trial_session,
    ) -> None:
        self._db = db
        self._schema_name = safe_sql_identifier(schema_name)
        self._trial_session_factory = trial_session_factory
        self._trial_db: Any | None = None
        self._trial_schema_token = None

    def __enter__(self) -> Any:
        self._trial_schema_token = bind_trial_schema(self._schema_name)
        try:
            self._trial_db = self._trial_session_factory(self._db)
            configure_trial_session(self._trial_db, self._schema_name)
            return self._trial_db
        except BaseException as exc:
            settlement_errors: list[TrialSessionSettlementError] = []
            try:
                if self._trial_db is not None:
                    self._settle("close", settlement_errors)
            finally:
                reset_trial_schema(self._trial_schema_token)
                self._trial_schema_token = None
            if settlement_errors:
                raise BaseExceptionGroup(
                    "isolated trial setup and session settlement both failed",
                    [exc, *settlement_errors],
                ) from None
            raise

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        settlement_errors: list[TrialSessionSettlementError] = []
        try:
            if self._trial_db is not None:
                operation = "commit" if exc_type is None else "rollback"
                self._settle(operation, settlement_errors)
                self._settle("close", settlement_errors)
        finally:
            if self._trial_schema_token is not None:
                reset_trial_schema(self._trial_schema_token)
                self._trial_schema_token = None

        if not settlement_errors:
            return
        if exc_value is not None:
            raise BaseExceptionGroup(
                "isolated trial body and session settlement both failed",
                [exc_value, *settlement_errors],
            ) from None
        if len(settlement_errors) == 1:
            error = settlement_errors[0]
            raise error from error.settlement_cause
        raise BaseExceptionGroup(
            "isolated trial session settlement failed",
            settlement_errors,
        ) from None

    def _settle(
        self,
        operation: str,
        errors: list[TrialSessionSettlementError],
    ) -> None:
        callback = getattr(self._trial_db, operation, None)
        if not callable(callback):
            errors.append(
                TrialSessionSettlementError(
                    operation,
                    TypeError(f"isolated trial session has no callable {operation}"),
                )
            )
            return
        try:
            callback()
        except BaseException as exc:
            errors.append(TrialSessionSettlementError(operation, exc))


class RoutePackageTrialStaging:
    def __init__(
        self,
        *,
        management_session_factory: SessionFactory = _management_session,
        trial_session_factory: SessionFactory = _trial_session,
    ) -> None:
        self._management_session_factory = management_session_factory
        self._trial_session_factory = trial_session_factory

    def schema_name(self, package_id: int, trial_run_id: int) -> str:
        return safe_sql_identifier(f"trial_pkg_{package_id}_run_{trial_run_id}")

    def artifact_namespace(self, package_id: int, trial_run_id: int) -> str:
        return f"trial-artifacts/{package_id}/{trial_run_id}"

    def prepare_trial_schema(self, db: Any, schema_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        with self._management_session_factory(db) as management_db:
            with management_db.begin():
                self.create_trial_schema(management_db, schema)

    def create_trial_schema(self, db: Any, schema_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        db.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
        for table_name in CORE_TRIAL_TABLES:
            table = safe_sql_identifier(table_name)
            db.execute(
                text(
                    f"CREATE TABLE IF NOT EXISTS {schema}.{table} "
                    f"(LIKE public.{table} INCLUDING DEFAULTS INCLUDING IDENTITY "
                    f"INCLUDING CONSTRAINTS INCLUDING INDEXES)"
                )
            )
            self._rebind_trial_primary_key_sequence(db, schema=schema, table=table)
        self._ensure_trial_schema_foreign_keys(db, schema=schema)

    def grant_trial_schema_access(self, db: Any, *, schema_name: str, role_name: str) -> None:
        schema = safe_sql_identifier(schema_name)
        role = safe_sql_identifier(role_name)
        db.execute(text(f"GRANT USAGE, CREATE ON SCHEMA {schema} TO {role}"))
        db.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}"))
        db.execute(text(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {schema} TO {role}"))
        # Trial transports share the platform's global limiter even though all
        # capture persistence remains confined to the cloned trial schema.
        db.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        db.execute(
            text(
                "GRANT SELECT, INSERT, UPDATE ON TABLE "
                f"public.apex_rate_limit_windows TO {role}"
            )
        )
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
        return TrialExecutionContext(
            db,
            schema_name=schema_name,
            trial_session_factory=self._trial_session_factory,
        )

    def drop_schema_transactionally(self, db: Session, schema_name: str) -> None:
        """Drop with caller governance state; delete bytes only after its outer commit."""
        schema = safe_sql_identifier(schema_name)
        db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        _schedule_trial_artifact_cleanup(db, schema)

    def drop_schema(self, db: Any, schema_name: str) -> None:
        """Independently commit schema/byte GC outside a governance transaction."""
        schema = safe_sql_identifier(schema_name)
        if (
            not callable(getattr(db, "get_bind", None))
            and self._management_session_factory is _management_session
        ):
            # Lightweight administrative adapters may already own their
            # transaction boundary.
            db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            remove_trial_artifact_storage(schema)
            return
        with self._management_session_factory(db) as management_db:
            with management_db.begin():
                management_db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        remove_trial_artifact_storage(schema)

    def _ensure_trial_schema_foreign_keys(self, db: Any, *, schema: str) -> None:
        foreign_keys = (
            (
                "fk_trial_artifacts_file",
                "artifacts",
                ("file_id",),
                (schema, "artifact_files"),
                ("id",),
            ),
            (
                "fk_trial_full_domains_apex_domain",
                "full_domains",
                ("apex_domain_id",),
                (schema, "apex_domains"),
                ("id",),
            ),
            (
                "fk_trial_script_trials_script",
                "script_trials",
                ("script_id",),
                ("public", "crawler_scripts"),
                ("id",),
            ),
            (
                "fk_trial_request_bodies_artifact",
                "request_bodies",
                ("artifact_id",),
                (schema, "artifacts"),
                ("id",),
            ),
            (
                "fk_trial_request_bodies_content_type",
                "request_bodies",
                ("request_content_type_code",),
                (schema, "content_type_codes"),
                ("id",),
            ),
            (
                "fk_trial_get_urls_full_domain",
                "get_urls",
                ("full_domain_id",),
                (schema, "full_domains"),
                ("id",),
            ),
            (
                "fk_trial_get_urls_scheme_code",
                "get_urls",
                ("scheme_code",),
                (schema, "scheme_codes"),
                ("id",),
            ),
            (
                "fk_trial_post_urls_full_domain",
                "post_urls",
                ("full_domain_id",),
                (schema, "full_domains"),
                ("id",),
            ),
            (
                "fk_trial_post_urls_scheme_code",
                "post_urls",
                ("scheme_code",),
                (schema, "scheme_codes"),
                ("id",),
            ),
            (
                "fk_trial_post_urls_content_type",
                "post_urls",
                ("request_content_type_code",),
                (schema, "content_type_codes"),
                ("id",),
            ),
            (
                "fk_trial_get_captures_url",
                "get_captures",
                ("url_id",),
                (schema, "get_urls"),
                ("id",),
            ),
            (
                "fk_trial_get_captures_script",
                "get_captures",
                ("script_id",),
                ("public", "crawler_scripts"),
                ("id",),
            ),
            (
                "fk_trial_get_captures_artifact",
                "get_captures",
                ("artifact_id",),
                (schema, "artifacts"),
                ("id",),
            ),
            (
                "fk_trial_get_captures_proxy_endpoint",
                "get_captures",
                ("proxy_endpoint_id",),
                ("public", "proxy_endpoints"),
                ("id",),
            ),
            (
                "fk_trial_get_captures_content_type",
                "get_captures",
                ("content_type_code",),
                (schema, "content_type_codes"),
                ("id",),
            ),
            (
                "fk_trial_post_captures_url",
                "post_captures",
                ("url_id",),
                (schema, "post_urls"),
                ("id",),
            ),
            (
                "fk_trial_post_captures_script",
                "post_captures",
                ("script_id",),
                ("public", "crawler_scripts"),
                ("id",),
            ),
            (
                "fk_trial_post_captures_request_body",
                "post_captures",
                ("request_body_id",),
                (schema, "request_bodies"),
                ("id",),
            ),
            (
                "fk_trial_post_captures_response_artifact",
                "post_captures",
                ("response_artifact_id",),
                (schema, "artifacts"),
                ("id",),
            ),
            (
                "fk_trial_post_captures_proxy_endpoint",
                "post_captures",
                ("proxy_endpoint_id",),
                ("public", "proxy_endpoints"),
                ("id",),
            ),
            (
                "fk_trial_post_captures_content_type",
                "post_captures",
                ("content_type_code",),
                (schema, "content_type_codes"),
                ("id",),
            ),
            (
                "fk_trial_site_ai_records_apex",
                "site_ai_record_views",
                ("apex_domain_id",),
                ("public", "apex_domains"),
                ("id",),
            ),
            (
                "fk_trial_site_ai_records_package",
                "site_ai_record_views",
                ("site_package_id",),
                ("public", "site_ai_packages"),
                ("id",),
            ),
            (
                "fk_trial_site_ai_records_script",
                "site_ai_record_views",
                ("script_id",),
                ("public", "crawler_scripts"),
                ("id",),
            ),
        )
        for (
            constraint_name,
            table_name,
            columns,
            (target_schema_name, target_table_name),
            target_columns,
        ) in foreign_keys:
            constraint = safe_sql_identifier(constraint_name)
            table = safe_sql_identifier(table_name)
            target_schema = safe_sql_identifier(target_schema_name)
            target_table = safe_sql_identifier(target_table_name)
            local_columns = ", ".join(safe_sql_identifier(column) for column in columns)
            referenced_columns = ", ".join(
                safe_sql_identifier(column) for column in target_columns
            )
            db.execute(
                text(
                    "DO $webarchiver$\n"
                    "BEGIN\n"
                    "    IF NOT EXISTS (\n"
                    "        SELECT 1 FROM pg_constraint\n"
                    f"        WHERE conname = '{constraint}'\n"
                    f"          AND conrelid = '{schema}.{table}'::regclass\n"
                    "    ) THEN\n"
                    f"        ALTER TABLE {schema}.{table} ADD CONSTRAINT {constraint} "
                    f"FOREIGN KEY ({local_columns}) REFERENCES {target_schema}.{target_table} "
                    f"({referenced_columns});\n"
                    "    END IF;\n"
                    "END;\n"
                    "$webarchiver$"
                )
            )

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
