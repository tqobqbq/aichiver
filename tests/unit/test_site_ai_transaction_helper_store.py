from __future__ import annotations

from datetime import UTC, datetime

import pytest

from webarchiver.artifact_identity import (
    artifact_advisory_lock_key,
    artifact_content_key,
)
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.capture_identity import capture_id_seed
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.integer_limits import SIGNED_INT64_MAX
from webarchiver.site_ai.platform_helpers import ArchiveRequest, FetchResult
from webarchiver.site_ai import invocation_child
from webarchiver.site_ai.transaction_helper_store import (
    _BoundedCache,
    PostgresTransactionHelperStore,
)

_TEST_MULTIPART_BOUNDARY = (
    "----WebArchiver-0123456789abcdef0123456789abcdef0123456789abcdef"
)


class _Transaction:
    def __init__(self, results: list[PlatformResult], events: list[object]) -> None:
        self.results = list(results)
        self.events = events

    def helper_execute(self, statement, parameters=None, *, max_rows=1):
        self.events.append(("sql", " ".join(statement.split()), parameters, max_rows))
        if not self.results:
            raise AssertionError("unexpected helper SQL")
        return self.results.pop(0)


class _Storage:
    def __init__(self, events: list[object]) -> None:
        self.events = events

    def write_allocated_bytes(self, data, *, file_id, offset):
        self.events.append(("write", file_id, offset, data))


def _result(columns: tuple[str, ...], *rows: tuple[object, ...]) -> PlatformResult:
    return PlatformResult(columns=columns, rows=rows)


def _summary_update_result(url_id: int) -> PlatformResult:
    return PlatformResult(
        columns=("url_id",),
        rows=((url_id,),),
        rowcount=1,
    )


def _store(
    results: list[PlatformResult],
    events: list[object],
    storage: _Storage,
    *,
    apex_domain_id: int = 17,
) -> PostgresTransactionHelperStore:
    return PostgresTransactionHelperStore(
        _Transaction(results, events),  # type: ignore[arg-type]
        apex_domain_id=apex_domain_id,
        storage_factory=lambda: storage,
        packfile_max_bytes=1024,
        multipart_boundary=_TEST_MULTIPART_BOUNDARY,
    )


def test_store_rejects_unpersistable_packfile_capacity() -> None:
    with pytest.raises(ValueError, match="packfile_max_bytes"):
        PostgresTransactionHelperStore(
            _Transaction([], []),  # type: ignore[arg-type]
            apex_domain_id=17,
            storage_factory=lambda: _Storage([]),
            packfile_max_bytes=SIGNED_INT64_MAX + 1,
            multipart_boundary=_TEST_MULTIPART_BOUNDARY,
        )


def test_identity_cache_is_bounded_lru() -> None:
    cache = _BoundedCache[str, int](max_entries=2)
    cache["first"] = 1
    cache["second"] = 2
    assert cache.get("first") == 1

    cache["third"] = 3

    assert list(cache.items()) == [("first", 1), ("third", 3)]


@pytest.mark.parametrize(
    "boundary_value",
    ("RemoteBoundary", _TEST_MULTIPART_BOUNDARY),
)
def test_content_type_raw_sql_never_accepts_a_boundary_value(
    boundary_value: str,
) -> None:
    events: list[object] = []
    store = _store([], events, _Storage(events))

    with pytest.raises(ValueError, match="must not contain a boundary value"):
        store._content_type_id(
            f"application/x-boundary-stream; boundary={boundary_value}"
        )

    assert events == []


def test_artifact_range_overflow_is_rejected_before_physical_write() -> None:
    events: list[object] = []
    storage = _Storage(events)
    store = _store(
        [
            _result(("locked",), (None,)),
            _result(("id",)),
            _result(("id", "written_bytes"), (7, SIGNED_INT64_MAX)),
            _result(("id", "written_bytes"), (8, SIGNED_INT64_MAX)),
        ],
        events,
        storage,
    )

    with pytest.raises(ValueError, match="artifact offset must be in"):
        store.store_artifact(b"x", None)

    assert not any(event[0] == "write" for event in events)


def test_artifact_allocation_checks_only_latest_pack_capacity_in_application() -> None:
    events: list[object] = []
    storage = _Storage(events)
    body = b"x"
    store = _store(
        [
            _result(("locked",), (None,)),
            _result(("id",)),
            _result(("id", "written_bytes"), (7, 1024)),
            _result(("id", "written_bytes"), (8, 0)),
            _result(("id",), (pack_artifact_id(8, 0),)),
        ],
        events,
        storage,
    )

    assert store.store_artifact(body, None) == pack_artifact_id(8, 0)

    allocation_event = next(
        event
        for event in events
        if event[0] == "sql" and "FROM public.artifact_files" in event[1]
    )
    allocation_sql = allocation_event[1]
    assert "WHERE" not in allocation_sql
    assert "ORDER BY id DESC" in allocation_sql
    assert "FOR UPDATE SKIP LOCKED" in allocation_sql
    assert "LIMIT 1" in allocation_sql
    assert allocation_event[2] is None
    assert ("write", 8, 0, body) in events


def test_submit_url_uses_only_transaction_helper_sql_and_keeps_storage_lazy() -> None:
    events: list[object] = []
    storage = _Storage(events)
    store = _store(
        [
            _result(
                ("id", "seen_http", "seen_https"),
                (1, False, True),
            ),
            _result(("id",), (2,)),
            _result(("id", "path"), (4, "/a?x=1")),
        ],
        events,
        storage,
    )

    assert store.submit_url("https://forum.example.com/a?x=1") == 4

    sql = [event[1] for event in events if event[0] == "sql"]
    assert len(sql) == 3
    assert all("public." in statement for statement in sql)
    get_url_lookup = next(
        statement for statement in sql if "public.get_urls AS urls" in statement
    )
    assert "JOIN public.get_url_states AS states" in get_url_lookup
    assert not any(
        "captures" in statement or "artifacts" in statement for statement in sql
    )
    assert not any(event[0] == "write" for event in events)


def test_submit_url_fails_closed_when_existing_identity_has_no_state() -> None:
    events: list[object] = []
    store = _store(
        [
            _result(("id", "seen_http", "seen_https"), (1, False, True)),
            _result(("id",), (2,)),
            _result(("id", "path")),
            _result(("id", "path")),
            _result(("id", "path")),
        ],
        events,
        _Storage(events),
    )

    with pytest.raises(RuntimeError, match="missing its 1:1 state row"):
        store.submit_url("https://forum.example.com/corrupt")

    get_url_sql = [
        event[1]
        for event in events
        if event[0] == "sql" and "public.get_urls" in event[1]
    ]
    assert len(get_url_sql) == 3
    assert "INSERT INTO public.get_url_states" in get_url_sql[1]
    assert all(
        "JOIN public.get_url_states AS states" in statement
        for statement in (get_url_sql[0], get_url_sql[2])
    )


def test_ensure_crawl_plan_inserts_host_bound_periodic_plan() -> None:
    events: list[object] = []
    store = _store(
        [
            _result(
                ("id", "apex_domain_id", "entrypoint", "interval_seconds"),
                (31, 17, "scan", 3600),
            )
        ],
        events,
        _Storage(events),
    )

    assert store.ensure_crawl_plan("scan", 3600) == 31

    assert len(events) == 1
    _, statement, parameters, max_rows = events[0]
    assert "INSERT INTO public.crawl_plans" in statement
    assert "ON CONFLICT ON CONSTRAINT uq_crawl_plans_entry DO NOTHING" in statement
    assert "RETURNING id, apex_domain_id, entrypoint, interval_seconds" in statement
    assert "statement_timestamp()" in statement
    assert "UPDATE" not in statement
    assert parameters == {
        "apex_domain_id": 17,
        "entrypoint": "scan",
        "interval_seconds": 3600,
        "status": 0,
    }
    assert max_rows == 1


def test_ensure_crawl_plan_conflict_selects_existing_without_rearming() -> None:
    events: list[object] = []
    columns = ("id", "apex_domain_id", "entrypoint", "interval_seconds")
    store = _store(
        [
            _result(columns),
            _result(columns, (44, 17, "scan", 86_400)),
        ],
        events,
        _Storage(events),
    )

    assert store.ensure_crawl_plan("scan", 3600) == 44

    assert len(events) == 2
    select = events[1]
    assert "SELECT id, apex_domain_id, entrypoint, interval_seconds" in select[1]
    assert "FROM ONLY public.crawl_plans" in select[1]
    assert select[2] == {"apex_domain_id": 17, "entrypoint": "scan"}
    combined_sql = " ".join(event[1] for event in events)
    assert "DO UPDATE" not in combined_sql
    assert "UPDATE ONLY public.crawl_plans" not in combined_sql
    assert "SET status" not in combined_sql


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ((31, 18, "scan", 3600), "apex identity"),
        ((31, 17, "other", 3600), "entrypoint identity"),
        ((31, 17, "scan", None), "stored crawl plan interval_seconds"),
        ((31, 17, "scan", 0), "stored crawl plan interval_seconds"),
    ],
)
def test_ensure_crawl_plan_rejects_untrusted_database_identity(
    row: tuple[object, ...],
    message: str,
) -> None:
    events: list[object] = []
    store = _store(
        [
            _result(
                ("id", "apex_domain_id", "entrypoint", "interval_seconds"),
                row,
            )
        ],
        events,
        _Storage(events),
    )

    with pytest.raises((RuntimeError, ValueError), match=message):
        store.ensure_crawl_plan("scan", 3600)


@pytest.mark.parametrize(
    ("entrypoint", "interval"),
    [
        ("", 1),
        (" scan", 1),
        ("scan\n", 1),
        ("x" * 201, 1),
        ("scan", True),
        ("scan", 0),
        ("scan", 2_147_483_648),
    ],
)
def test_ensure_crawl_plan_rejects_invalid_inputs_before_sql(
    entrypoint: object,
    interval: object,
) -> None:
    events: list[object] = []
    store = _store([], events, _Storage(events))

    with pytest.raises((TypeError, ValueError)):
        store.ensure_crawl_plan(entrypoint, interval)  # type: ignore[arg-type]

    assert events == []


def test_child_ensure_crawl_plan_sends_only_public_arguments_and_checks_id() -> None:
    class Helper:
        def __init__(self) -> None:
            self.calls: list[object] = []

        def call(self, method, parameters):
            self.calls.append((method, parameters))
            return 73

    helper = Helper()
    context = invocation_child.InvocationContext(
        object(),  # type: ignore[arg-type]
        helper,  # type: ignore[arg-type]
        apex_domain_id=17,
        apex_hostname="example.test",
    )

    assert context.ensure_crawl_plan("scan", 3600) == 73
    assert helper.calls == [
        (
            "ensure_crawl_plan",
            {"entrypoint": "scan", "interval_seconds": 3600},
        )
    ]


@pytest.mark.parametrize("value", [True, None, "73"])
def test_child_ensure_crawl_plan_rejects_invalid_return(value: object) -> None:
    class Helper:
        def call(self, method, parameters):
            return value

    context = invocation_child.InvocationContext(
        object(),  # type: ignore[arg-type]
        Helper(),  # type: ignore[arg-type]
        apex_domain_id=17,
        apex_hostname="example.test",
    )

    with pytest.raises(RuntimeError, match="invalid identifier"):
        context.ensure_crawl_plan("scan", 3600)


def test_child_ensure_crawl_plan_accepts_zero_database_identity() -> None:
    class Helper:
        def call(self, method, parameters):
            return 0

    context = invocation_child.InvocationContext(
        object(),  # type: ignore[arg-type]
        Helper(),  # type: ignore[arg-type]
        apex_domain_id=17,
        apex_hostname="example.test",
    )

    assert context.ensure_crawl_plan("scan", 3600) == 0


def test_child_store_artifact_accepts_zero_locator_identity() -> None:
    class Helper:
        def call(self, method, parameters):
            assert method == "store_artifact"
            assert parameters == {"data": b"", "content_type": None}
            return 0

    context = invocation_child.InvocationContext(
        object(),  # type: ignore[arg-type]
        Helper(),  # type: ignore[arg-type]
        apex_domain_id=17,
        apex_hostname="example.test",
    )

    assert context.store_artifact(b"") == 0


def test_standalone_artifact_reuses_packed_content_key_without_reading_bytes() -> None:
    events: list[object] = []
    storage = _Storage(events)
    body = b"exact bytes"
    store = _store(
        [
            _result(("locked",), (None,)),
            _result(("id",)),
            _result(("id", "written_bytes")),
            _result(("id", "written_bytes"), (7, 0)),
            _result(("id",), (pack_artifact_id(7, 0),)),
            _result(("locked",), (None,)),
            _result(
                ("id",),
                (pack_artifact_id(7, 0),),
            ),
        ],
        events,
        storage,
    )

    assert store.store_artifact(body, "text/plain") == pack_artifact_id(7, 0)
    assert store.store_artifact(body, "application/octet-stream") == pack_artifact_id(7, 0)

    expected_content_key = artifact_content_key(body)
    write_index = next(
        index for index, event in enumerate(events) if event[0] == "write"
    )
    metadata_index = next(
        index
        for index, event in enumerate(events)
        if event[0] == "sql" and "WITH claimed AS" in event[1]
    )
    metadata_sql = events[metadata_index][1]
    metadata_parameters = events[metadata_index][2]
    assert "id, content_key" in metadata_sql
    assert "file_id" not in metadata_sql.split("INSERT INTO public.artifacts", 1)[1].split("SELECT", 1)[0]
    assert "size_bytes" not in metadata_sql
    assert "content_hash" not in metadata_sql
    assert "CAST(%(content_key)s AS uuid)" in metadata_sql
    assert metadata_parameters["content_key"] == str(expected_content_key)
    assert metadata_parameters["artifact_id"] == pack_artifact_id(7, 0)
    assert isinstance(metadata_parameters["content_key"], str)
    existing_event = next(
        event
        for event in events
        if event[0] == "sql" and "FROM public.artifacts AS artifact" in event[1]
    )
    existing_sql = existing_event[1]
    assert "artifact.content_key = CAST(%(content_key)s AS uuid)" in existing_sql
    assert "size_bytes" not in existing_sql
    assert "content_hash" not in existing_sql
    assert existing_event[2] == {"content_key": str(expected_content_key)}
    lock_event = next(
        event
        for event in events
        if event[0] == "sql" and "pg_advisory_xact_lock" in event[1]
    )
    assert lock_event[2] == {"key": artifact_advisory_lock_key(expected_content_key)}
    allocation_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "FROM public.artifact_files" in event[1]
    )
    assert 'artifact."offset"' not in existing_sql
    assert "JOIN public.artifact_files" not in existing_sql
    assert "ORDER BY id DESC" in allocation_sql
    assert write_index < metadata_index
    assert sum(event[0] == "write" for event in events) == 1
    assert not any(
        event[0] == "sql" and "content_type_codes" in event[1] for event in events
    )


def test_site_ai_empty_artifact_seed_avoids_allocation_and_following_payload_starts_at_one() -> None:
    events: list[object] = []
    storage = _Storage(events)
    payload = b"nonempty"
    artifact_columns = ("id",)
    store = _store(
        [
            _result(("locked",), (None,)),
            _result(artifact_columns, (0,)),
            _result(("locked",), (None,)),
            _result(artifact_columns),
            _result(("id", "written_bytes"), (0, 1)),
            _result(("id",), (pack_artifact_id(0, 1),)),
        ],
        events,
        storage,
    )

    assert store.store_artifact(b"", None) == 0
    assert store.store_artifact(payload, None) == pack_artifact_id(0, 1)
    assert not any(event[0] == "write" and event[-1] == b"" for event in events)
    assert ("write", 0, 1, payload) in events
    metadata_parameters = [
        event[2]
        for event in events
        if event[0] == "sql" and "WITH claimed AS" in event[1]
    ]
    assert [parameters["offset"] for parameters in metadata_parameters] == [1]
    assert [parameters["new_end"] for parameters in metadata_parameters] == [
        1 + len(payload),
    ]


def test_get_archive_writes_one_explicit_capture_graph() -> None:
    events: list[object] = []
    storage = _Storage(events)
    finished = datetime(2026, 8, 2, 3, 4, 6, tzinfo=UTC)
    elapsed_ns = 1_000_000_000
    capture_id = capture_id_seed(finished, elapsed_ns).capture_id
    store = _store(
        [
            _result(
                ("id", "seen_http", "seen_https"),
                (1, False, True),
            ),
            _result(("id",), (2,)),
            _result(
                ("id", "path"),
            ),
            _result(("id", "path"), (4, "/archive")),
            _result(("locked",), (None,)),
            _result(("id",)),
            _result(("id", "written_bytes")),
            _result(("id", "written_bytes"), (0, 1)),
            _result(("id",), (pack_artifact_id(0, 1),)),
            _result(("id",), (9,)),
            _result(("id",), (capture_id,)),
            _result(("id",), (capture_id,)),
            _summary_update_result(4),
        ],
        events,
        storage,
    )

    value = store.archive_capture(
        ArchiveRequest(
            "https://example.com/archive",
            "GET",
            b"",
            None,
            elapsed_ns=elapsed_ns,
            finished_at=finished,
        ),
        FetchResult(
            b"<html></html>",
            200,
            "Text/HTML; Charset=UTF-8",
            "https://example.com/archive",
            {},
        ),
    )

    assert value == {
        "capture_kind": "get",
        "capture_id": capture_id,
        "url_id": 4,
        "artifact_id": pack_artifact_id(0, 1),
        "http_status": 200,
        "content_type": 'text/html; charset="UTF-8"',
        "final_url": "https://example.com/archive",
        "finished_at": finished,
    }
    get_url_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "INSERT INTO public.get_urls" in event[1]
    )
    assert "first_seen_at" not in get_url_sql
    assert "INSERT INTO public.get_url_states" in get_url_sql
    assert (
        sum(
            event[0] == "sql" and "INSERT INTO public.get_captures" in event[1]
            for event in events
        )
        == 1
    )
    assert not any(
        event[0] == "sql" and "post_captures" in event[1] for event in events
    )
    graph_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "FROM public.get_captures AS c" in event[1]
    )
    assert "JOIN public.artifact_files AS response_file" in graph_sql
    assert "response.id >= 0" in graph_sql
    assert "response_file.id = (response.id >> 40)" in graph_sql
    assert f"response_file.written_bytes >= (response.id & {(1 << 40) - 1})" in graph_sql
    assert "get_byte(uuid_send(response.content_key), 4)::bigint" in graph_sql
    summary_event = next(
        event
        for event in events
        if event[0] == "sql" and "UPDATE ONLY public.get_url_states" in event[1]
    )
    assert summary_event[1].count(
        "last_capture_id IS NULL OR last_capture_id < %(capture_id)s"
    ) == 2
    assert "ELSE last_capture_id" in summary_event[1]
    assert "ELSE last_http_status" in summary_event[1]
    assert summary_event[2] == {
        "url_id": 4,
        "capture_id": capture_id,
        "http_status": 200,
    }
    graph_index = next(
        index
        for index, event in enumerate(events)
        if event[0] == "sql" and "FROM public.get_captures AS c" in event[1]
    )
    assert graph_index < events.index(summary_event)


@pytest.mark.parametrize("rowcount", (None, 0, 2))
def test_get_capture_summary_fails_closed_on_abnormal_update_count(
    rowcount: int | None,
) -> None:
    events: list[object] = []
    result = PlatformResult(
        columns=("url_id",),
        rows=((4,),) if rowcount else (),
        rowcount=rowcount,
    )
    store = _store([result], events, _Storage(events))

    with pytest.raises(RuntimeError, match="state row is missing or ambiguous"):
        store._record_get_capture_summary(
            url_id=4,
            capture_id=17,
            http_status=204,
        )

    assert len(events) == 1


def test_get_archive_pk_conflict_retries_only_the_duration_tick() -> None:
    events: list[object] = []
    storage = _Storage(events)
    finished = datetime(2026, 8, 2, 3, 4, 6, tzinfo=UTC)
    elapsed_ns = 1_000_000_000
    seed = capture_id_seed(finished, elapsed_ns)
    next_capture_id = seed.capture_id + 1
    store = _store(
        [
            _result(("id", "seen_http", "seen_https"), (1, False, True)),
            _result(("id",), (2,)),
            _result(("id", "path"), (4, "/archive")),
            _result(("locked",), (None,)),
            _result(("id",), (8,)),
            _result(("id",), (9,)),
            _result(("id",)),
            _result(("id",), (next_capture_id,)),
            _result(("id",), (next_capture_id,)),
            _summary_update_result(4),
        ],
        events,
        storage,
    )

    value = store.archive_capture(
        ArchiveRequest(
            "https://example.com/archive",
            "GET",
            b"",
            None,
            elapsed_ns=elapsed_ns,
            finished_at=finished,
        ),
        FetchResult(
            b"body",
            200,
            "text/plain",
            "https://example.com/archive",
            {},
        ),
    )

    assert value["capture_id"] == next_capture_id
    inserts = [
        event
        for event in events
        if event[0] == "sql" and "INSERT INTO public.get_captures" in event[1]
    ]
    assert [event[2]["capture_id"] for event in inserts] == [
        seed.capture_id,
        next_capture_id,
    ]
    assert all("ON CONFLICT (id) DO NOTHING" in event[1] for event in inserts)


def test_get_archive_normalizes_incomplete_multipart_before_storage() -> None:
    events: list[object] = []
    storage = _Storage(events)
    finished = datetime(2026, 8, 2, 3, 4, 6, tzinfo=UTC)
    elapsed_ns = 1_000_000_000
    capture_id = capture_id_seed(finished, elapsed_ns).capture_id
    source = (
        b"--stream\r\n" b"Content-Type: image/jpeg\r\n" b"\r\n" b"partial JPEG payload"
    )
    fixed_boundary = _TEST_MULTIPART_BOUNDARY
    expected = source.replace(
        b"--stream",
        b"--" + fixed_boundary.encode("ascii"),
        1,
    )
    store = _store(
        [
            _result(
                ("id", "seen_http", "seen_https"),
                (1, False, True),
            ),
            _result(("id",), (2,)),
            _result(("id", "path")),
            _result(("id", "path"), (4, "/stream")),
            _result(("locked",), (None,)),
            _result(("id",)),
            _result(("id", "written_bytes")),
            _result(("id", "written_bytes"), (0, 1)),
            _result(("id",), (pack_artifact_id(0, 1),)),
            _result(("id",), (9,)),
            _result(("id",), (capture_id,)),
            _result(("id",), (capture_id,)),
            _summary_update_result(4),
        ],
        events,
        storage,
    )

    value = store.archive_capture(
        ArchiveRequest(
            "https://example.com/stream",
            "GET",
            b"",
            None,
            elapsed_ns=elapsed_ns,
            finished_at=finished,
        ),
        FetchResult(
            source,
            200,
            "multipart/x-mixed-replace; boundary=stream",
            "https://example.com/stream",
            {},
        ),
    )

    assert value["content_type"] == "multipart/x-mixed-replace; boundary"
    assert ("write", 0, 1, expected) in events
    content_type_sql = [
        event
        for event in events
        if event[0] == "sql" and "content_type_codes" in event[1]
    ]
    assert content_type_sql[0][2] == {"name": "multipart/x-mixed-replace; boundary"}


def test_post_archive_links_the_normalized_request_artifact_directly() -> None:
    events: list[object] = []
    storage = _Storage(events)
    request_source_boundary = b"RequestSourceBoundary"
    response_source_boundary = b"ResponseSourceBoundary"
    request_body = (
        b"--"
        + request_source_boundary
        + b"\r\n\r\nrequest\r\n--"
        + request_source_boundary
        + b"--"
    )
    response_body = (
        b"--"
        + response_source_boundary
        + b"\r\n\r\nresponse\r\n--"
        + response_source_boundary
        + b"--"
    )
    finished = datetime(2026, 8, 2, 3, 4, 6, tzinfo=UTC)
    elapsed_ns = 1_000_000_000
    capture_id = capture_id_seed(finished, elapsed_ns).capture_id
    artifact_columns = ("id",)
    store = _store(
        [
            _result(("id",), (1,)),
            _result(
                ("id", "seen_http", "seen_https"),
                (2, False, True),
            ),
            _result(("id",), (3,)),
            _result(("id", "path"), (4, "/submit")),
            _result(("locked",), (None,)),
            _result(
                artifact_columns,
                (11,),
            ),
            _result(("locked",), (None,)),
            _result(
                artifact_columns,
                (12,),
            ),
            _result(("id",), (capture_id,)),
            _result(("id",), (capture_id,)),
        ],
        events,
        storage,
    )

    value = store.archive_capture(
        ArchiveRequest(
            "https://example.com/submit",
            "POST",
            request_body,
            "application/x-boundary-stream; boundary=RequestSourceBoundary",
            elapsed_ns=elapsed_ns,
            finished_at=finished,
        ),
        FetchResult(
            response_body,
            201,
            "application/x-boundary-stream; boundary=ResponseSourceBoundary",
            "https://example.com/submit",
            {},
        ),
    )

    assert value["capture_id"] == capture_id
    assert value["request_artifact_id"] == 11
    assert value["response_artifact_id"] == 12
    assert value["content_type"] == "application/x-boundary-stream; boundary"
    fixed = _TEST_MULTIPART_BOUNDARY.encode("ascii")
    expected_request_body = request_body.replace(request_source_boundary, fixed)
    expected_response_body = response_body.replace(response_source_boundary, fixed)
    artifact_content_keys = [
        event[2]["content_key"]
        for event in events
        if event[0] == "sql"
        and isinstance(event[2], dict)
        and "content_key" in event[2]
    ]
    assert artifact_content_keys == [
        str(artifact_content_key(expected_request_body)),
        str(artifact_content_key(expected_response_body)),
    ]
    content_type_parameters = [
        event[2]
        for event in events
        if event[0] == "sql"
        and "content_type_codes" in event[1]
        and event[2] == {"name": "application/x-boundary-stream; boundary"}
    ]
    assert content_type_parameters == [
        {"name": "application/x-boundary-stream; boundary"}
    ]
    assert request_source_boundary.decode("ascii") not in str(content_type_parameters)
    assert response_source_boundary.decode("ascii") not in str(content_type_parameters)
    assert _TEST_MULTIPART_BOUNDARY not in str(content_type_parameters)
    insert_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "INSERT INTO public.post_captures" in event[1]
    )
    assert "request_artifact_id" in insert_sql
    assert "request_body_id" not in insert_sql
    assert "trigger_type" not in insert_sql
    assert " status" not in insert_sql
    assert not any(event[0] == "write" for event in events)
    graph_sql = next(
        event[1]
        for event in events
        if event[0] == "sql" and "FROM public.post_captures AS c" in event[1]
    )
    assert "JOIN public.artifact_files AS request_file" in graph_sql
    assert "JOIN public.artifact_files AS response_file" in graph_sql
    assert "get_byte(uuid_send(request.content_key), 4)::bigint" in graph_sql
    assert "get_byte(uuid_send(response.content_key), 4)::bigint" in graph_sql
    assert not any(
        event[0] == "sql" and "UPDATE ONLY public.get_url_states" in event[1]
        for event in events
    )
