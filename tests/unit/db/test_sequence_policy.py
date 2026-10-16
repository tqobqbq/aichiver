"""ORM identities are the single source of every PostgreSQL sequence."""

from __future__ import annotations

from sqlalchemy.dialects import postgresql

from aichiver.db.models import Base
from aichiver.db.models.base import (
    HIGH_THROUGHPUT_SEQUENCE_CACHE,
    SignedInt16,
    SignedInt32,
    SignedInt64,
)
from aichiver.db.schema_status.sequences import _expected_sequence_policy
from aichiver.integer_limits import (
    SIGNED_INT16_MAX,
    SIGNED_INT16_MIN,
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    SIGNED_INT64_MIN,
)
from tests.unit.db.schema_support import postgresql_table_ddl

_TYPE_MINIMUM = {
    SignedInt16: SIGNED_INT16_MIN,
    SignedInt32: SIGNED_INT32_MIN,
    SignedInt64: SIGNED_INT64_MIN,
}


def _identity_columns():
    return {
        f"{table.name}.{column.name}": column
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if column.identity is not None
    }


def test_every_generated_key_is_an_explicit_by_default_identity() -> None:
    identities = _identity_columns()

    assert set(identities) == {
        "apex_domains.id",
        "artifact_files.id",
        "content_type_codes.id",
        "crawl_plans.id",
        "full_domains.id",
        "get_urls.id",
        "llm_jobs.id",
        "post_urls.id",
        "site_ai_packages.id",
        "topic_page_labels.id",
        "topic_term_candidates.id",
    }
    assert not any(column.identity.always for column in identities.values())
    for table in Base.metadata.sorted_tables:
        assert "SERIAL" not in postgresql_table_ddl(table.name), table.name


def test_surrogate_identities_start_at_their_type_minimum() -> None:
    for name, column in _identity_columns().items():
        # Artifact file numbers are packed into non-negative locators.
        start = 1 if name == "artifact_files.id" else _TYPE_MINIMUM[type(column.type)]
        assert (column.identity.start, column.identity.minvalue) == (start, start), (
            name
        )


def test_only_high_throughput_identities_cache_ids_per_session() -> None:
    caches = {
        name: column.identity.cache
        for name, column in _identity_columns().items()
        if column.identity.cache is not None
    }

    assert caches == {
        "get_urls.id": HIGH_THROUGHPUT_SEQUENCE_CACHE,
        "post_urls.id": HIGH_THROUGHPUT_SEQUENCE_CACHE,
        "topic_term_candidates.id": HIGH_THROUGHPUT_SEQUENCE_CACHE,
    }
    assert HIGH_THROUGHPUT_SEQUENCE_CACHE == 1024


def test_expected_sequence_policy_derives_from_identity_and_column_type() -> None:
    dialect = postgresql.dialect()
    tables = Base.metadata.tables

    assert _expected_sequence_policy(
        tables["content_type_codes"].c.id,
        dialect=dialect,
    ) == {
        "type": "smallint",
        "start": SIGNED_INT16_MIN,
        "increment": 1,
        "minvalue": SIGNED_INT16_MIN,
        "maxvalue": SIGNED_INT16_MAX,
        "cache": 1,
        "cycle": False,
    }
    assert _expected_sequence_policy(tables["get_urls"].c.id, dialect=dialect) == {
        "type": "integer",
        "start": SIGNED_INT32_MIN,
        "increment": 1,
        "minvalue": SIGNED_INT32_MIN,
        "maxvalue": SIGNED_INT32_MAX,
        "cache": 1024,
        "cycle": False,
    }
    assert _expected_sequence_policy(
        tables["artifact_files"].c.id,
        dialect=dialect,
    ) == {
        "type": "integer",
        "start": 1,
        "increment": 1,
        "minvalue": 1,
        "maxvalue": SIGNED_INT32_MAX,
        "cache": 1,
        "cycle": False,
    }
