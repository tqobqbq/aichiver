import sqlalchemy as sa
import pytest
from sqlalchemy.dialects import postgresql

from webarchiver.db.bootstrap import bootstrap_database
from webarchiver.db.models import Base
from webarchiver.db.schema_status import (
    FINAL_SCHEMA_REVISION,
    _actual_foreign_key_signatures,
    _format_foreign_key_signature,
    _metadata_table_fingerprint,
    _normalize_default,
    _owner_signature_drift,
    _required_index_catalog_drift,
    _sequence_policy_fingerprint,
    _sequence_owner_persistence_drift,
    build_schema_status,
    reset_schema,
)
from webarchiver.route_packages.execution_context import ExecutionScopeRequired
from webarchiver.settings import get_settings
from webarchiver.storage.local_backend import LocalArtifactStorage


class _ExecutionFence:
    def __init__(self, *, fail_on_assertion: int | None = None) -> None:
        self.assertions = 0
        self.fail_on_assertion = fail_on_assertion
        self.quarantined_by: BaseException | None = None

    def assert_active(self) -> None:
        self.assertions += 1
        if self.assertions == self.fail_on_assertion:
            raise ConnectionError("execution fence was lost")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.quarantined_by = cause


def _reset(engine: sa.Engine, fence: _ExecutionFence) -> dict[str, object]:
    with engine.connect() as connection:
        settings = get_settings()
        previous_owner_role = settings.database_owner_role
        settings.database_owner_role = str(
            connection.scalar(sa.text("SELECT current_user"))
        )
        connection.rollback()
        try:
            return reset_schema(connection, execution_scope=fence)
        finally:
            settings.database_owner_role = previous_owner_role


def test_reset_schema_recreates_the_fresh_baseline(postgres_engine: sa.Engine) -> None:
    engine = postgres_engine
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE obsolete_table (id INTEGER PRIMARY KEY)")
        )

    fence = _ExecutionFence()
    status = _reset(engine, fence)

    assert FINAL_SCHEMA_REVISION == "0001_fresh_schema"
    assert status["reasons"] == ["database schema matches ORM metadata"]
    assert status["status"] == "ready", status
    assert status["current_revision"] == FINAL_SCHEMA_REVISION
    assert status["missing_tables"] == []
    assert "obsolete_table" not in sa.inspect(engine).get_table_names()
    assert {
        "crawler_scripts",
        "script_trials",
        "site_ai_trial_runs",
        "site_ai_record_views",
    }.isdisjoint(sa.inspect(engine).get_table_names())
    inspector = sa.inspect(engine)
    assert "sweep_completions" not in inspector.get_table_names()
    assert {column["name"] for column in inspector.get_columns("sweep_state")} == {
        "id",
        "cursor",
        "sweep_started_at",
    }
    assert status["postgresql_version_num"] >= 180000
    assert status["project_second_function_ready"] is True
    assert status["capture_storage_ready"] is True
    assert status["table_persistence_ready"] is True
    assert status["owner_ready"] is True
    assert status["owner_drift"] == []
    assert status["index_catalog_drift"] == {}
    assert status["primary_key_drift"] == {}
    assert fence.assertions >= 3
    assert fence.quarantined_by is None


def test_fresh_bootstrap_matches_schema_fingerprint(
    postgres_engine: sa.Engine,
    tmp_path,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence()
    _reset(engine, fence)
    with sa.orm.Session(engine) as db:
        bootstrap_database(
            db,
            storage=LocalArtifactStorage(str(tmp_path / "artifacts")),
        )

    status = build_schema_status(engine, execution_scope=fence)

    assert status["status"] == "ready", status
    assert status["structure_ready"] is True
    assert status["fingerprint"]


def test_reset_is_reentrant_with_the_project_second_function(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    first = _reset(postgres_engine, fence)
    second = _reset(postgres_engine, fence)

    assert first["status"] == "ready", first
    assert second["status"] == "ready", second
    assert second["project_second_function_drift"] == []


def test_schema_status_detects_project_second_function_body_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("""
                CREATE OR REPLACE FUNCTION public.webarchiver_project_second(
                    value timestamptz
                ) RETURNS integer
                LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
                SET search_path = ''
                AS 'SELECT 7'
                """))

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["project_second_function_ready"] is False
    drift = " ".join(status["project_second_function_drift"])
    assert "language" in drift
    assert "body" in drift


def test_schema_status_detects_project_second_function_acl_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "REVOKE EXECUTE ON FUNCTION "
                "public.webarchiver_project_second(timestamptz) FROM PUBLIC"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert any("acl" in item for item in status["project_second_function_drift"])

    repaired = _reset(postgres_engine, fence)
    assert repaired["status"] == "ready", repaired


def test_schema_status_detects_storage_width_and_capture_default_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN last_attempted_at TYPE BIGINT"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN last_error_kind TYPE INTEGER"
            )
        )
        connection.execute(
            sa.text("ALTER TABLE get_captures ALTER COLUMN id SET DEFAULT 1")
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert any(
        "last_attempted_at type" in item
        for item in status["column_layout_drift"]["get_url_states"]
    )
    assert any(
        "last_error_kind type" in item
        for item in status["column_layout_drift"]["get_url_states"]
    )
    assert any(
        "sequence/default" in item
        for item in status["column_layout_drift"]["get_captures"]
    )


def test_schema_status_detects_all_get_url_state_default_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN score SET DEFAULT 7"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN topic_score DROP DEFAULT"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN last_http_status SET DEFAULT 204"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    drift = status["column_layout_drift"]["get_url_states"]
    assert "score default is '7'; expected '0'" in drift
    assert "topic_score default is None; expected '0'" in drift
    assert "last_http_status default is '204'; expected None" in drift


def test_schema_status_validates_sequence_managed_defaults_separately(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text("ALTER TABLE apex_domains ALTER COLUMN id DROP DEFAULT")
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["sequence_policy_ready"] is False
    assert status["sequence_policy_drift"] == [
        "apex_domains.id sequence default is None; "
        "expected \"nextval('apex_domains_id_seq'::regclass)\""
    ]
    assert "apex_domains" not in status["column_layout_drift"]


def test_schema_status_detects_missing_changed_and_reordered_primary_keys(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "DROP CONSTRAINT get_url_states_pkey"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ADD CONSTRAINT get_url_states_pkey PRIMARY KEY (score)"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_captures "
                "DROP CONSTRAINT get_captures_pkey"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE apex_rate_limit_windows "
                "DROP CONSTRAINT apex_rate_limit_windows_pkey"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE apex_rate_limit_windows "
                "ADD CONSTRAINT apex_rate_limit_windows_pkey "
                "PRIMARY KEY (duration_ns, apex_hostname)"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    assert status["primary_key_drift"] == {
        "apex_rate_limit_windows": [
            "primary key columns are (duration_ns, apex_hostname); "
            "expected (apex_hostname, duration_ns)"
        ],
        "get_captures": ["primary key is missing; expected (id)"],
        "get_url_states": [
            "primary key columns are (score); expected (url_id)"
        ],
    }
    assert any(reason.startswith("Primary-key drift:") for reason in status["reasons"])


def test_schema_status_detects_nulls_not_distinct_unique_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE full_domains "
                "DROP CONSTRAINT uq_full_domains_apex_subdomain"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE full_domains ADD CONSTRAINT "
                "uq_full_domains_apex_subdomain "
                "UNIQUE (apex_domain_id, subdomain)"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["missing_unique_constraints"] == {
        "full_domains": [
            "uq_full_domains_apex_subdomain UNIQUE NULLS NOT DISTINCT "
            "(apex_domain_id, subdomain)"
        ]
    }
    assert status["extra_unique_constraints"] == {
        "full_domains": [
            "uq_full_domains_apex_subdomain UNIQUE "
            "(apex_domain_id, subdomain)"
        ]
    }


def test_schema_status_freezes_required_index_access_and_ordering(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("DROP INDEX ix_llm_jobs_apex_domain_id"))
        connection.execute(
            sa.text(
                "CREATE INDEX ix_llm_jobs_apex_domain_id "
                "ON llm_jobs USING brin (apex_domain_id)"
            )
        )
        connection.execute(sa.text("DROP INDEX ix_topic_page_labels_recent"))
        connection.execute(
            sa.text(
                "CREATE INDEX ix_topic_page_labels_recent "
                "ON topic_page_labels "
                "(created_at ASC NULLS FIRST, id DESC NULLS LAST)"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    missing = " ".join(
        status["missing_indexes"]["llm_jobs"]
        + status["missing_indexes"]["topic_page_labels"]
    )
    extra = " ".join(
        status["extra_indexes"]["llm_jobs"]
        + status["extra_indexes"]["topic_page_labels"]
    )
    assert "ix_llm_jobs_apex_domain_id INDEX USING btree" in missing
    assert "ix_llm_jobs_apex_domain_id INDEX USING brin" in extra
    assert "created_at DESC NULLS FIRST" in missing
    assert "created_at ASC NULLS FIRST" in extra
    assert "id DESC NULLS LAST" in extra


def test_required_index_catalog_state_rejects_invalid_or_nonlive_index() -> None:
    table = Base.metadata.tables["llm_jobs"]
    states = {
        (table.name, str(index.name)): (True, True, True)
        for index in table.indexes
    }
    states[(table.name, "ix_llm_jobs_apex_domain_id")] = (False, True, False)

    assert _required_index_catalog_drift(table, states) == [
        "ix_llm_jobs_apex_domain_id state is "
        "valid=False, ready=True, live=False; expected all true"
    ]


def test_metadata_fingerprint_source_includes_pk_order_and_server_defaults() -> None:
    dialect = postgresql.dialect()
    composite = _metadata_table_fingerprint(
        Base.metadata.tables["apex_rate_limit_windows"],
        dialect=dialect,
    )
    get_state = _metadata_table_fingerprint(
        Base.metadata.tables["get_url_states"],
        dialect=dialect,
    )
    topic_labels = _metadata_table_fingerprint(
        Base.metadata.tables["topic_page_labels"],
        dialect=dialect,
    )
    full_domains = _metadata_table_fingerprint(
        Base.metadata.tables["full_domains"],
        dialect=dialect,
    )

    assert "primary_key=(apex_hostname, duration_ns)" in composite
    assert (
        "score:SMALLINT:nullable=False:primary_key=False:"
        "autoincrement=auto:default='0':identity=None"
    ) in get_state
    assert (
        "uncertainty:SMALLINT:nullable=False:primary_key=False:"
        "autoincrement=auto:default='100':identity=None"
    ) in get_state
    assert "foreign_keys=" in get_state
    assert (
        "ix_topic_page_labels_recent INDEX USING btree "
        "(created_at DESC NULLS FIRST OPCLASS <default>, "
        "id DESC NULLS FIRST OPCLASS <default>) STATE VALID READY LIVE"
    ) in topic_labels
    assert "UNIQUE NULLS NOT DISTINCT (apex_domain_id, subdomain)" in full_domains
    assert _sequence_policy_fingerprint(
        "proxy_endpoints.id",
        1,
        dialect=dialect,
    ) == (
        "proxy_endpoints.id:owner=database_owner:persistence=permanent:"
        "cache=1:type=smallint:min=1:max=32767"
    )


def test_owner_comparison_uses_database_owner_not_another_drifted_object() -> None:
    assert _owner_signature_drift(
        "webarchiver_owner",
        {
            "schema public": "wrong_owner",
            "table alembic_version": "wrong_owner",
            "function public.webarchiver_project_second(timestamptz)": (
                "wrong_owner"
            ),
        },
    ) == [
        "function public.webarchiver_project_second(timestamptz) owner is "
        "'wrong_owner'; expected 'webarchiver_owner'",
        "schema public owner is 'wrong_owner'; expected 'webarchiver_owner'",
        "table alembic_version owner is 'wrong_owner'; expected "
        "'webarchiver_owner'",
    ]

    assert _sequence_owner_persistence_drift(
        "get_urls.id",
        {
            "sequence_owner": "wrong_owner",
            "sequence_persistence": "t",
        },
        expected_owner="webarchiver_owner",
    ) == [
        "get_urls.id sequence owner is 'wrong_owner'; expected "
        "'webarchiver_owner'",
        "get_urls.id sequence persistence is 't'; expected 'p'",
    ]


def test_schema_status_detects_unexpected_foreign_key_enforcement_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states ADD CONSTRAINT "
                "get_url_states_url_id_fkey FOREIGN KEY (url_id) "
                "REFERENCES get_urls (id) ON DELETE CASCADE "
                "DEFERRABLE INITIALLY DEFERRED NOT VALID"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert "get_url_states" not in status["missing_foreign_keys"]
    extra = " ".join(status["extra_foreign_keys"]["get_url_states"])
    assert "DEFERRABLE INITIALLY DEFERRED NOT VALID ENFORCED" in extra


def test_foreign_key_signature_freezes_schema_and_enforcement() -> None:
    class _Inspector:
        @staticmethod
        def get_foreign_keys(_table_name: str) -> list[dict[str, object]]:
            return [
                {
                    "name": "get_url_states_url_id_fkey",
                    "constrained_columns": ["url_id"],
                    "referred_schema": "archive",
                    "referred_table": "get_urls",
                    "referred_columns": ["id"],
                    "options": {"ondelete": "CASCADE"},
                }
            ]

    signature = next(
        iter(
            _actual_foreign_key_signatures(
                _Inspector(),  # type: ignore[arg-type]
                "get_url_states",
                current_schema="public",
                catalog_states={
                    ("get_url_states", "get_url_states_url_id_fkey"): (
                        True,
                        False,
                    )
                },
            )
        )
    )

    rendered = _format_foreign_key_signature(signature)
    assert "REFERENCES archive.get_urls (id)" in rendered
    assert rendered.endswith("VALID NOT ENFORCED")


def test_schema_status_detects_sequence_domain_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text("ALTER SEQUENCE proxy_endpoints_id_seq MAXVALUE 32000")
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["sequence_policy_ready"] is False
    assert any(
        "proxy_endpoints.id sequence min/max is 1/32000; expected 1/32767"
        in item
        for item in status["sequence_policy_drift"]
    )


def test_schema_status_requires_permanent_tables(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("ALTER TABLE sweep_state SET UNLOGGED"))

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["table_persistence_ready"] is False
    assert status["table_persistence_drift"] == [
        "sweep_state persistence is 'unlogged'; expected 'permanent'"
    ]
    assert any(
        reason.startswith("Table persistence drift:")
        for reason in status["reasons"]
    )


@pytest.mark.parametrize(
    ("rendered", "normalized"),
    (
        ("((0)::SMALLINT)", "0"),
        ("(false)::pg_catalog.bool", "false"),
        (
            "(public.webarchiver_project_second(CURRENT_TIMESTAMP))",
            "webarchiver_project_second(current_timestamp)",
        ),
    ),
)
def test_default_normalization_ignores_catalog_cast_and_parenthesis_rendering(
    rendered: str,
    normalized: str,
) -> None:
    assert _normalize_default(rendered) == normalized


def test_schema_gate_rejects_a_pre_18_server_before_inspection(
    postgres_engine: sa.Engine,
) -> None:
    original = postgres_engine.dialect.server_version_info
    postgres_engine.dialect.server_version_info = (17, 7)
    try:
        with pytest.raises(RuntimeError, match="PostgreSQL 18 or newer"):
            build_schema_status(
                postgres_engine,
                execution_scope=_ExecutionFence(),
            )
    finally:
        postgres_engine.dialect.server_version_info = original


def test_fresh_constraints_keep_business_domains_without_generic_id_checks(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine, _ExecutionFence())

    invalid_statements = (
        """
        INSERT INTO runtime_settings
            (created_at, updated_at, key, value_json)
        VALUES (-1, 0, 'invalid-project-second', '{}'::jsonb)
        """,
        """
        INSERT INTO sweep_state (sweep_started_at, cursor, id)
        VALUES (0, 0, 2)
        """,
    )
    for statement in invalid_statements:
        with pytest.raises(sa.exc.IntegrityError):
            with postgres_engine.begin() as connection:
                connection.execute(sa.text(statement))

    with postgres_engine.begin() as connection:
        connection.execute(sa.text("""
                INSERT INTO proxy_endpoints
                    (success_count, failure_count, id, weight, health, enabled, proxy_url)
                VALUES (0, 0, 0, 100, 0, true, 'http://zero-proxy')
                """))
        connection.execute(sa.text("""
                INSERT INTO get_captures
                    (id, artifact_id, url_id, content_type_code)
                VALUES (0, 1, 1, 1)
                """))
        connection.execute(sa.text("""
                INSERT INTO site_ai_packages (id, is_active)
                VALUES (0, true)
                """))
        connection.execute(sa.text("""
                INSERT INTO apex_domains (
                    id, crawl_count, success_count, failure_count,
                    seen_http, seen_https, apex_hostname
                ) VALUES (1, 0, 0, 0, false, true, 'example.com')
                """))
        connection.execute(sa.text("""
                INSERT INTO full_domains (id, apex_domain_id, subdomain)
                VALUES (1, 1, NULL)
                """))
        connection.execute(sa.text("""
                INSERT INTO get_urls (
                    id, full_domain_id, is_https, path_digest, path
                ) VALUES (
                    1, 1, true,
                    '00000000-0000-0000-0000-000000000001'::uuid,
                    '/'
                )
                """))

    for invalid_code in (-1, 21):
        with pytest.raises(sa.exc.IntegrityError):
            with postgres_engine.begin() as connection:
                connection.execute(
                    sa.text("""
                        INSERT INTO get_url_states (url_id, last_error_kind)
                        VALUES (1, :invalid_code)
                        """),
                    {"invalid_code": invalid_code},
                )

    with postgres_engine.begin() as connection:
        connection.execute(sa.text("""
                INSERT INTO get_url_states (url_id, last_error_kind)
                VALUES (1, 20)
                """))
        assert (
            connection.scalar(
                sa.text("SELECT last_error_kind FROM get_url_states WHERE url_id = 1")
            )
            == 20
        )

    # Capture graph integrity is intentionally application-verified: raw SQL
    # may insert dangling identities because all Capture FKs are gone.
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("""
                INSERT INTO get_captures
                    (id, artifact_id, url_id, content_type_code)
                VALUES (1, 1, 1, 1)
                """))
        assert connection.scalar(sa.text("SELECT count(*) FROM get_captures")) == 2


def test_schema_status_reports_missing_fresh_columns(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE alembic_version (version_num VARCHAR(255) PRIMARY KEY)"
            )
        )
        connection.execute(
            sa.text("INSERT INTO alembic_version VALUES (:revision)"),
            {"revision": FINAL_SCHEMA_REVISION},
        )
        connection.execute(
            sa.text("CREATE TABLE site_ai_packages (id INTEGER PRIMARY KEY)")
        )

    status = build_schema_status(
        engine,
        execution_scope=_ExecutionFence(),
    )

    assert status["status"] == "not_ready"
    assert "is_active" in status["missing_columns"]["site_ai_packages"]


def test_package_owned_extra_tables_do_not_make_core_schema_unready(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence()
    _reset(engine, fence)
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE package_data (id INTEGER PRIMARY KEY)")
        )

    status = build_schema_status(engine, execution_scope=fence)

    assert status["status"] == "ready", status
    assert status["extra_tables"] == ["package_data"]


def test_schema_engine_access_requires_execution_fence_before_checkout(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    checkouts = 0

    @sa.event.listens_for(engine, "checkout")
    def checked_out(*_args) -> None:
        nonlocal checkouts
        checkouts += 1

    with pytest.raises(ExecutionScopeRequired, match="execution fence"):
        build_schema_status(engine)
    assert checkouts == 0


def test_reset_schema_rechecks_and_quarantines_lost_precommit_fence(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence(fail_on_assertion=2)
    with pytest.raises(ConnectionError, match="execution fence was lost"):
        _reset(engine, fence)
    assert fence.assertions == 2
    assert isinstance(fence.quarantined_by, ConnectionError)


def test_reset_schema_quarantines_unknown_commit_outcome(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    fence = _ExecutionFence()
    failure = OSError("schema COMMIT reply was lost")

    @sa.event.listens_for(engine, "commit")
    def lose_commit_reply(_connection) -> None:
        raise failure

    with pytest.raises(OSError, match="COMMIT reply was lost"):
        _reset(engine, fence)
    assert fence.assertions == 2
    assert fence.quarantined_by is failure
