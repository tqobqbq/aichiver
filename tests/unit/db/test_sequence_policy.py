"""ORM identities are the single source of every PostgreSQL sequence."""

from __future__ import annotations

from aichiver.db.models import Base
from aichiver.db.models.base import (
    HIGH_THROUGHPUT_SEQUENCE_CACHE,
    SignedInt16,
    SignedInt32,
    SignedInt64,
)
from aichiver.integer_limits import (
    SIGNED_INT16_MIN,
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
        "capture_requests.id",
        "full_domains.id",
        "get_urls.id",
        "llm_jobs.id",
        "post_urls.id",
        "runtime_failure_events.id",
        "site_ai_packages.id",
        "topic_page_labels.id",
    }
    assert not any(column.identity.always for column in identities.values())
    for table in Base.metadata.sorted_tables:
        assert "SERIAL" not in postgresql_table_ddl(table.name), table.name


def test_identities_start_at_zero_for_bootstrap_or_at_their_type_minimum() -> None:
    for name, column in _identity_columns().items():
        start = (
            0 if name in {"artifact_files.id", "site_ai_packages.id"}
            else _TYPE_MINIMUM[type(column.type)]
        )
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
    }
    assert HIGH_THROUGHPUT_SEQUENCE_CACHE == 1024
