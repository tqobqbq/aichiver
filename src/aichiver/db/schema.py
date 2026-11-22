"""The fresh schema: ORM metadata plus PostgreSQL primitives it cannot express."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

from aichiver.db.models import Base
from aichiver.time import PROJECT_EPOCH_UTC, PROJECT_SECOND_MAX

FINAL_SCHEMA_REVISION = "0001_fresh_schema"

REQUIRE_POSTGRESQL_18_SQL = """
DO $aichiver_postgresql_version$
BEGIN
    IF current_setting('server_version_num')::integer < 180000 THEN
        RAISE EXCEPTION
            'Aichiver requires PostgreSQL 18 or newer (found %)',
            current_setting('server_version')
            USING ERRCODE = '0A000';
    END IF;
END;
$aichiver_postgresql_version$
"""

PROJECT_SECOND_FUNCTION_NAME = "aichiver_project_second"
PROJECT_SECOND_FUNCTION_BODY = f"""
DECLARE
    encoded numeric;
BEGIN
    encoded := floor(
        EXTRACT(
            EPOCH FROM (
                value - TIMESTAMPTZ '{PROJECT_EPOCH_UTC.strftime("%Y-%m-%d %H:%M:%S+00")}'
            )
        )
    );
    IF encoded < 0 OR encoded > {PROJECT_SECOND_MAX} THEN
        RAISE EXCEPTION 'timestamp is outside the ProjectSecond horizon: %', value
            USING ERRCODE = '22003';
    END IF;
    RETURN encoded::integer;
END;
"""
PROJECT_SECOND_FUNCTION_SQL = f"""
CREATE OR REPLACE FUNCTION public.{PROJECT_SECOND_FUNCTION_NAME}(value timestamptz)
RETURNS integer
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = ''
AS $aichiver_project_second$
{PROJECT_SECOND_FUNCTION_BODY.strip()}
$aichiver_project_second$
"""


def create_schema(connection: Connection) -> None:
    """Create an empty PostgreSQL 18+ schema in the caller's transaction.

    Alembic also supplies an offline connection, so always emit the full DDL
    rather than inspecting a possibly existing schema.
    """
    connection.execute(text(REQUIRE_POSTGRESQL_18_SQL))
    connection.execute(text(PROJECT_SECOND_FUNCTION_SQL))
    Base.metadata.create_all(connection, checkfirst=False)
