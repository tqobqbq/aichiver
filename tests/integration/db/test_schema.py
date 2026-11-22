"""Exercise fresh DDL and the explicit destructive rebuild on an isolated database."""

import sqlalchemy as sa

from aichiver.config import get_settings
from aichiver.db.models import Base
from aichiver.db.reset import reset_schema
from aichiver.db.schema import FINAL_SCHEMA_REVISION


def _reset(engine: sa.Engine) -> dict[str, object]:
    settings = get_settings()
    previous_owner = settings.database_owner_role
    with engine.connect() as connection:
        settings.database_owner_role = connection.scalar(sa.text("SELECT current_user"))
        connection.rollback()
        try:
            return reset_schema(connection)
        finally:
            settings.database_owner_role = previous_owner


def test_reset_schema_recreates_the_fresh_baseline(postgres_engine: sa.Engine) -> None:
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE obsolete_table (id INTEGER PRIMARY KEY)"))

    status = _reset(postgres_engine)

    assert status == {"status": "ready", "current_revision": FINAL_SCHEMA_REVISION}
    assert set(sa.inspect(postgres_engine).get_table_names()) == set(Base.metadata.tables) | {"alembic_version"}
    with postgres_engine.connect() as connection:
        assert connection.scalar(sa.text("SELECT version_num FROM alembic_version")) == FINAL_SCHEMA_REVISION


def test_reset_is_reentrant_with_the_project_second_function(postgres_engine: sa.Engine) -> None:
    _reset(postgres_engine)
    _reset(postgres_engine)
    with postgres_engine.connect() as connection:
        assert connection.scalar(sa.text(
            "SELECT aichiver_project_second(TIMESTAMPTZ '2026-08-01 00:00:01+00')"
        )) == 1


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
                INSERT INTO site_ai_packages (id)
                VALUES (0)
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
                    best_parent_pct,
                    processing_completed_count,
                    score_version
                FROM get_url_states
                WHERE url_id = 1
                """)).one() == (21, -1, None, -1, -1)
        connection.execute(
            sa.text("UPDATE get_url_states SET best_parent_pct = 0 WHERE url_id = 1")
        )
        assert connection.scalar(
            sa.text("SELECT best_parent_pct FROM get_url_states WHERE url_id = 1")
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
