import sqlalchemy as sa

import pytest

from aichiver.db.bootstrap import bootstrap_database

from aichiver.db.schema_status import (
    FINAL_SCHEMA_REVISION,
    build_schema_status,
    reset_schema,
)


from aichiver.config import get_settings

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage



def _reset(engine: sa.Engine) -> dict[str, object]:
    with engine.connect() as connection:
        settings = get_settings()
        previous_owner_role = settings.database_owner_role
        settings.database_owner_role = str(
            connection.scalar(sa.text("SELECT current_user"))
        )
        connection.rollback()
        try:
            return reset_schema(connection)
        finally:
            settings.database_owner_role = previous_owner_role


def test_reset_schema_recreates_the_fresh_baseline(postgres_engine: sa.Engine) -> None:
    engine = postgres_engine
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE obsolete_table (id INTEGER PRIMARY KEY)")
        )

    status = _reset(engine)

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
        "urgency_policy_state",
    }
    assert status["postgresql_version_num"] >= 180000
    assert not status["project_second_function_drift"]
    assert not status["capture_storage_drift"]
    assert not status["table_persistence_drift"]
    assert not status["owner_drift"]
    assert status["owner_drift"] == []
    assert status["index_catalog_drift"] == {}
    assert status["primary_key_drift"] == {}


def test_fresh_bootstrap_matches_exact_schema_contract(
    postgres_engine: sa.Engine,
    tmp_path,
) -> None:
    engine = postgres_engine
    _reset(engine)
    with sa.orm.Session(engine) as db:
        bootstrap_database(
            db,
            storage=LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20),
        )

    status = build_schema_status(engine)

    assert status["status"] == "ready", status
    assert status["structure_ready"] is True
    assert "fingerprint" not in status


def test_reset_is_reentrant_with_the_project_second_function(
    postgres_engine: sa.Engine,
) -> None:
    first = _reset(postgres_engine)
    second = _reset(postgres_engine)

    assert first["status"] == "ready", first
    assert second["status"] == "ready", second
    assert second["project_second_function_drift"] == []


def test_schema_status_detects_project_second_function_body_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("""
                CREATE OR REPLACE FUNCTION public.aichiver_project_second(
                    value timestamptz
                ) RETURNS integer
                LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
                SET search_path = ''
                AS 'SELECT 7'
                """))

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["project_second_function_drift"]
    drift = " ".join(status["project_second_function_drift"])
    assert "language" in drift
    assert "body" in drift


def test_schema_status_detects_project_second_function_acl_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "REVOKE EXECUTE ON FUNCTION "
                "public.aichiver_project_second(timestamptz) FROM PUBLIC"
            )
        )

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert any("acl" in item for item in status["project_second_function_drift"])

    repaired = _reset(postgres_engine)
    assert repaired["status"] == "ready", repaired


def test_schema_status_detects_storage_width_and_capture_default_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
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

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert any(
        "modify_type get_url_states.last_processing_attempted_at" in item
        for item in status["metadata_drift"]
    )
    assert any(
        "modify_type get_url_states.last_processing_error_kind" in item
        for item in status["metadata_drift"]
    )
    assert any(
        "id default is" in item
        for item in status["column_layout_drift"]["get_captures"]
    )


def test_schema_status_detects_all_get_url_state_default_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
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

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    drift = status["column_layout_drift"]["get_url_states"]
    assert "score default is '7'; expected '0'" in drift
    assert "topic_score default is None; expected '0'" in drift
    assert "last_http_status default is '204'; expected None" in drift
    assert "one_hop_score default is '0'; expected None" in drift
    assert "processing_completed_count default is '7'; expected '0'" in drift
    assert "score_version default is '9'; expected '0'" in drift


@pytest.mark.parametrize(
    ("statement", "expected_drift"),
    (
        (
            "ALTER TABLE apex_domains ALTER COLUMN id DROP IDENTITY",
            ["apex_domains.id is missing its identity sequence"],
        ),
        (
            "ALTER TABLE apex_domains ALTER COLUMN id SET GENERATED ALWAYS",
            ["apex_domains.id must be a GENERATED BY DEFAULT AS IDENTITY column"],
        ),
        (
            "ALTER TABLE apex_domains ALTER COLUMN id "
            "SET START WITH 1 SET MINVALUE 1 RESTART",
            [
                "apex_domains.id sequence start is 1; expected -2147483648",
                "apex_domains.id sequence minvalue is 1; expected -2147483648",
            ],
        ),
        (
            "ALTER SEQUENCE content_type_codes_id_seq MAXVALUE 32000",
            ["content_type_codes.id sequence maxvalue is 32000; expected 32767"],
        ),
        (
            "ALTER SEQUENCE artifact_files_id_seq "
            "MINVALUE -2147483648 START WITH -2147483648",
            [
                "artifact_files.id sequence start is -2147483648; expected 1",
                "artifact_files.id sequence minvalue is -2147483648; expected 1",
            ],
        ),
    ),
)
def test_schema_status_derives_sequence_policy_from_orm_identities(
    postgres_engine: sa.Engine,
    statement: str,
    expected_drift: list[str],
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text(statement))

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["sequence_policy_drift"]
    assert status["sequence_policy_drift"] == expected_drift
    assert "apex_domains" not in status["column_layout_drift"]


def test_schema_status_detects_missing_changed_and_reordered_primary_keys(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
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

    status = build_schema_status(postgres_engine)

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
    assert any(reason.startswith("primary_key_drift:") for reason in status["reasons"])


def test_schema_status_detects_nulls_not_distinct_unique_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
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

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert "remove_constraint full_domains.uq_full_domains_apex_subdomain (apex_domain_id, subdomain)" in status["metadata_drift"]
    assert "add_constraint full_domains.uq_full_domains_apex_subdomain (apex_domain_id, subdomain)" in status["metadata_drift"]


def test_schema_status_freezes_required_index_access_and_ordering(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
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

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["index_catalog_drift"]["llm_jobs"] == [
        "ix_llm_jobs_apex_domain_id using is 'brin'; expected 'btree'"
    ]
    assert "remove_index topic_page_labels.ix_topic_page_labels_recent (created_at, id)" in status["metadata_drift"]
    assert "add_index topic_page_labels.ix_topic_page_labels_recent (created_at, id)" in status["metadata_drift"]


def test_schema_status_detects_unexpected_foreign_key_enforcement_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE get_url_states ADD CONSTRAINT "
                "get_url_states_url_id_fkey FOREIGN KEY (url_id) "
                "REFERENCES get_urls (id) ON DELETE CASCADE "
                "DEFERRABLE INITIALLY DEFERRED NOT VALID"
            )
        )

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert "remove_fk get_url_states.get_url_states_url_id_fkey (url_id)" in status["metadata_drift"]
    assert status["constraint_catalog_drift"]["get_url_states"] == [
        "get_url_states_url_id_fkey validated=False, enforced=True; expected both true"
    ]


def test_schema_status_rejects_any_check_constraint(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(
            sa.text(
                "ALTER TABLE crawl_plans ADD CONSTRAINT ck_crawl_plans_interval "
                "CHECK (interval_seconds > 0)"
            )
        )

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["constraint_catalog_drift"] == {
        "crawl_plans": ["unexpected CHECK ck_crawl_plans_interval"]
    }


def test_schema_status_requires_permanent_tables(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("ALTER TABLE sweep_state SET UNLOGGED"))

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["table_persistence_drift"]
    assert status["table_persistence_drift"] == [
        "sweep_state persistence is 'unlogged'; expected 'permanent'"
    ]
    assert any(
        reason.startswith("table_persistence_drift:") for reason in status["reasons"]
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

            )
    finally:
        postgres_engine.dialect.server_version_info = original


def test_fresh_schema_has_no_generic_id_or_capture_graph_checks(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)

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

    )

    assert status["status"] == "not_ready"
    assert "add_column site_ai_packages.is_active" in status["metadata_drift"]


def test_package_owned_extra_tables_do_not_make_core_schema_unready(
    postgres_engine: sa.Engine,
) -> None:
    engine = postgres_engine
    _reset(engine)
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE package_data (id INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY)")
        )

    status = build_schema_status(engine)

    assert status["status"] == "ready", status
    assert status["extra_tables"] == ["package_data"]


@pytest.mark.parametrize(
    ("default", "expected_value", "expected_status"),
    (
        ("((100)::boolean)::integer", 1, "not_ready"),
        ("(100)::smallint", 100, "ready"),
    ),
)
def test_schema_status_preserves_default_cast_semantics(
    postgres_engine: sa.Engine,
    default: str,
    expected_value: int,
    expected_status: str,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text(
            "ALTER TABLE get_url_states ALTER COLUMN uncertainty "
            f"SET DEFAULT {default}"
        ))
        connection.execute(sa.text(
            "ALTER TABLE site_ai_packages ALTER COLUMN is_active "
            "SET DEFAULT (false)::boolean"
        ))
        assert connection.scalar(sa.text(
            "INSERT INTO get_url_states (url_id) VALUES (42) RETURNING uncertainty"
        )) == expected_value

    status = build_schema_status(postgres_engine)

    assert status["status"] == expected_status, status
    if expected_status == "not_ready":
        assert any(
            "uncertainty default is" in item
            for item in status["column_layout_drift"]["get_url_states"]
        )
    else:
        assert status["column_layout_drift"] == {}


@pytest.mark.parametrize("initially", ("IMMEDIATE", "DEFERRED"))
@pytest.mark.parametrize(
    ("table", "constraint", "definition"),
    (
        ("get_url_states", "get_url_states_pkey", "PRIMARY KEY (url_id)"),
        (
            "full_domains",
            "uq_full_domains_apex_subdomain",
            "UNIQUE NULLS NOT DISTINCT (apex_domain_id, subdomain)",
        ),
    ),
)
def test_schema_status_detects_primary_and_unique_constraint_timing_drift(
    postgres_engine: sa.Engine,
    table: str,
    constraint: str,
    definition: str,
    initially: str,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text(f"ALTER TABLE {table} DROP CONSTRAINT {constraint}"))
        connection.execute(sa.text(
            f"ALTER TABLE {table} ADD CONSTRAINT {constraint} "
            f"{definition} DEFERRABLE INITIALLY {initially}"
        ))

    status = build_schema_status(postgres_engine)

    assert status["status"] == "not_ready"
    assert status["constraint_catalog_drift"][table] == [
        f"{constraint} deferrable=True, "
        f"initially_deferred={initially == 'DEFERRED'}; expected "
        "deferrable=False, initially_deferred=False"
    ]
