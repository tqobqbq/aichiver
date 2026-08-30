import sqlalchemy as sa

import pytest

from aichiver.db.bootstrap import bootstrap_database

from aichiver.db.schema_status import (
    FINAL_SCHEMA_REVISION,
    build_schema_status,
    reset_schema,
)

from aichiver.execution_gates.context import ExecutionScopeRequired

from aichiver.settings import get_settings

from aichiver.storage.local_backend import LocalArtifactStorage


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
        "fixed_tail",
        "threshold_round",
        "urgency_policy_version",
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
                CREATE OR REPLACE FUNCTION public.aichiver_project_second(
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
                "public.aichiver_project_second(timestamptz) FROM PUBLIC"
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
                "ALTER COLUMN last_processing_attempted_at TYPE BIGINT"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN last_processing_error_kind TYPE INTEGER"
            )
        )
        connection.execute(
            sa.text("ALTER TABLE get_captures ALTER COLUMN id SET DEFAULT 1")
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert any(
        "last_processing_attempted_at type" in item
        for item in status["column_layout_drift"]["get_url_states"]
    )
    assert any(
        "last_processing_error_kind type" in item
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
            sa.text("ALTER TABLE get_url_states " "ALTER COLUMN score SET DEFAULT 7")
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states " "ALTER COLUMN topic_score DROP DEFAULT"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN last_http_status SET DEFAULT 204"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN one_hop_score SET DEFAULT 0"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ALTER COLUMN processing_completed_count SET DEFAULT 7"
            )
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states " "ALTER COLUMN score_version SET DEFAULT 9"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    drift = status["column_layout_drift"]["get_url_states"]
    assert "score default is '7'; expected '0'" in drift
    assert "topic_score default is None; expected '0'" in drift
    assert "last_http_status default is '204'; expected None" in drift
    assert "one_hop_score default is '0'; expected None" in drift
    assert "processing_completed_count default is '7'; expected '0'" in drift
    assert "score_version default is '9'; expected '0'" in drift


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
            sa.text("ALTER TABLE get_url_states " "DROP CONSTRAINT get_url_states_pkey")
        )
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states "
                "ADD CONSTRAINT get_url_states_pkey PRIMARY KEY (score)"
            )
        )
        connection.execute(
            sa.text("ALTER TABLE get_captures " "DROP CONSTRAINT get_captures_pkey")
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
                "PRIMARY KEY (duration_seconds, apex_hostname)"
            )
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    assert status["primary_key_drift"] == {
        "apex_rate_limit_windows": [
            "primary key columns are (duration_seconds, apex_hostname); "
            "expected (apex_hostname, duration_seconds)"
        ],
        "get_captures": ["primary key is missing; expected (id)"],
        "get_url_states": ["primary key columns are (score); expected (url_id)"],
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
            "uq_full_domains_apex_subdomain UNIQUE " "(apex_domain_id, subdomain)"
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


def test_schema_status_detects_sequence_domain_drift(
    postgres_engine: sa.Engine,
) -> None:
    fence = _ExecutionFence()
    _reset(postgres_engine, fence)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text("ALTER SEQUENCE content_type_codes_id_seq MAXVALUE 32000")
        )

    status = build_schema_status(postgres_engine, execution_scope=fence)

    assert status["status"] == "not_ready"
    assert status["sequence_policy_ready"] is False
    assert any(
        "content_type_codes.id sequence min/max is 1/32000; expected 1/32767" in item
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
        reason.startswith("Table persistence drift:") for reason in status["reasons"]
    )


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
        INSERT INTO sweep_state (
            id, cursor, sweep_started_at, fixed_tail,
            threshold_round, urgency_policy_version
        ) VALUES (2, 0, 0, 0, 0, 'policy')
        """,
        """
        INSERT INTO sweep_state (
            id, cursor, sweep_started_at, fixed_tail,
            threshold_round, urgency_policy_version
        ) VALUES (1, 2, 0, 1, 0, 'policy')
        """,
        """
        INSERT INTO sweep_state (
            id, cursor, sweep_started_at, fixed_tail,
            threshold_round, urgency_policy_version
        ) VALUES (1, 0, 0, -1, 0, 'policy')
        """,
        """
        INSERT INTO sweep_state (
            id, cursor, sweep_started_at, fixed_tail,
            threshold_round, urgency_policy_version
        ) VALUES (1, 0, 0, 0, 1000001, 'policy')
        """,
        """
        INSERT INTO sweep_state (
            id, cursor, sweep_started_at, fixed_tail,
            threshold_round, urgency_policy_version
        ) VALUES (1, 0, 0, 0, 0, '')
        """,
    )
    for statement in invalid_statements:
        with pytest.raises(sa.exc.IntegrityError):
            with postgres_engine.begin() as connection:
                connection.execute(sa.text(statement))

    with postgres_engine.begin() as connection:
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
                INSERT INTO apex_domains (id, apex_hostname)
                VALUES (1, 'example.com')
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

    # WP10 deliberately removed the five GetUrlState CHECK constraints. Raw
    # SQL can therefore contain out-of-contract codes/counters; ORM decoding
    # and application validation are the fail-closed boundary.
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("""
                INSERT INTO get_url_states (
                    url_id,
                    last_processing_error_kind,
                    last_fetch_error_kind,
                    processing_completed_count,
                    score_version
                ) VALUES (1, 21, -1, -1, -1)
                """))
        assert connection.execute(sa.text("""
                SELECT
                    last_processing_error_kind,
                    last_fetch_error_kind,
                    one_hop_score,
                    processing_completed_count,
                    score_version
                FROM get_url_states
                WHERE url_id = 1
                """)).one() == (21, -1, None, -1, -1)
        connection.execute(
            sa.text("UPDATE get_url_states SET one_hop_score = 0 WHERE url_id = 1")
        )
        assert connection.scalar(
            sa.text("SELECT one_hop_score FROM get_url_states WHERE url_id = 1")
        ) == 0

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
