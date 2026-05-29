import hashlib
import gzip
from types import SimpleNamespace
from unittest.mock import MagicMock

import webarchiver.script_runtime.context as script_context_module
import webarchiver.storage.shared as shared_storage_module
from webarchiver.db.models import GetArtifact, PendingNetworkResponse, PostArtifact, TopicLinkEdge, TopicLinkObservation
from webarchiver.script_runtime.context import ScriptContext


def test_script_context_type_exists() -> None:
    assert ScriptContext is not None


def test_script_context_tracks_script_id_only() -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)

    assert ctx.db is db
    assert ctx.script_id == 7


def test_script_context_trial_methods_delegate_to_script_helpers(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    def fake_record_script_trial(db_arg, *, script_id, **kwargs):
        calls.append(("record_script_trial", (db_arg, script_id, kwargs)))
        return "trial-row"

    def fake_get_script_trial_summary(db_arg, script_id):
        calls.append(("get_script_trial_summary", (db_arg, script_id)))
        return {"script_id": script_id}

    def fake_can_enable_real_ddl(db_arg, script_id):
        calls.append(("can_enable_real_ddl", (db_arg, script_id)))
        return True

    monkeypatch.setattr(script_context_module, "record_script_trial", fake_record_script_trial)
    monkeypatch.setattr(script_context_module, "get_script_trial_summary", fake_get_script_trial_summary)
    monkeypatch.setattr(script_context_module, "can_enable_real_ddl", fake_can_enable_real_ddl)

    assert (
        ctx.record_trial(
            capture_kind="get",
            capture_id=1,
            success=True,
            self_validation_passed=True,
            validation_report_json=None,
        )
        == "trial-row"
    )
    assert ctx.trial_summary() == {"script_id": 7}
    assert ctx.can_enable_real_ddl() is True
    assert calls == [
        (
            "record_script_trial",
            (
                db,
                7,
                {
                    "capture_kind": "get",
                    "capture_id": 1,
                    "success": True,
                    "self_validation_passed": True,
                    "validation_report_json": None,
                },
            ),
        ),
        ("get_script_trial_summary", (db, 7)),
        ("can_enable_real_ddl", (db, 7)),
    ]


def test_script_context_uses_storage_helpers(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple[object, ...]]] = []

    monkeypatch.setattr(
        "webarchiver.script_runtime.context.get_or_create_apex_domain",
        lambda *args: calls.append(("apex", args)) or "apex-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.context.get_or_create_full_domain",
        lambda *args: calls.append(("full", args)) or "full-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.context.get_or_create_url",
        lambda *args: calls.append(("url", args)) or "url-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.context.store_get_artifact",
        lambda *args: calls.append(("artifact", args)) or "artifact-row",
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.context.store_post_artifact",
        lambda *args: calls.append(("post-artifact", args)) or "post-artifact-row",
    )

    assert ctx.get_or_create_apex_domain("https://example.com") == "apex-row"
    assert ctx.get_or_create_full_domain("https://example.com") == "full-row"
    assert ctx.get_or_create_url("https://example.com", "post") == "url-row"
    assert ctx.store_get_artifact(b"data", "text/html") == "artifact-row"
    assert ctx.store_post_artifact(b"post-data", "application/json") == "post-artifact-row"

    assert calls == [
        ("apex", (db, "https://example.com")),
        ("full", (db, "https://example.com")),
        ("url", (db, "https://example.com", "post")),
        ("artifact", (db, b"data", "text/html")),
        ("post-artifact", (db, b"post-data", "application/json")),
    ]


def test_shared_storage_builds_content_addressed_artifact_key_by_namespace_and_digest() -> None:
    digest = hashlib.sha256(b"<html>body</html>").hexdigest()

    assert shared_storage_module.content_addressed_artifact_key(
        namespace="get-artifacts",
        content_hash=digest,
        content_type="text/html; charset=utf-8",
    ) == f"get-artifacts/{digest[:2]}/{digest}.html"
    assert shared_storage_module.content_addressed_artifact_key(
        namespace="post-artifacts",
        content_hash=digest,
        content_type="application/json",
    ) == f"post-artifacts/{digest[:2]}/{digest}.bin"


def test_store_post_artifact_reuses_existing_content_addressed_payload_without_storage_write(monkeypatch) -> None:
    existing = PostArtifact(
        id=9,
        storage_path="post-artifacts/ex/existing.bin",
        content_hash=hashlib.sha256(b"payload").hexdigest(),
        size_bytes=len(b"payload"),
        content_type_code=3,
        is_deleted=False,
    )
    db = _FakeDb({PostArtifact: [existing]})
    storage = MagicMock()
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)

    row = shared_storage_module.store_post_artifact(db, b"payload", "application/json")

    assert row is existing
    storage.put_bytes.assert_not_called()
    assert db.added == []
    assert row.payload_kind == "raw_request_body"
    assert row.payload_role == "request_evidence"
    assert row.payload_storage_backend == "artifact_storage"
    assert row.payload_hash_algorithm == "sha256"


def test_store_get_artifact_writes_content_addressed_payload_once(monkeypatch) -> None:
    payload = b"<html>body</html>"
    digest = hashlib.sha256(payload).hexdigest()
    stored = SimpleNamespace(storage_key=f"get-artifacts/{digest[:2]}/{digest}.html", content_hash=digest, size_bytes=len(payload))
    storage = MagicMock()
    storage.put_bytes.return_value = stored
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage_module.content_type_codes, "get_or_create", lambda *args: 4)
    db = _FakeDb({GetArtifact: []})

    row = shared_storage_module.store_get_artifact(db, payload, "text/html")

    storage.put_bytes.assert_called_once_with(f"get-artifacts/{digest[:2]}/{digest}.html", payload, content_type="text/html")
    assert row.storage_path == f"get-artifacts/{digest[:2]}/{digest}.html"
    assert row.content_hash == digest
    assert row.size_bytes == len(payload)
    assert row.payload_kind == "raw_response_body"
    assert row.payload_role == "primary"
    assert row.payload_storage_backend == "artifact_storage"
    assert row.payload_hash_algorithm == "sha256"


def test_pending_network_response_body_envelope_round_trips_large_compressible_payload() -> None:
    payload = (b"<script>console.log('cached');</script>" * 200)

    encoded = shared_storage_module.encode_pending_response_body(payload, content_type="application/javascript")

    assert encoded.startswith(shared_storage_module.PENDING_RESPONSE_BODY_ENVELOPE_MAGIC)
    assert len(encoded) < len(payload)
    assert shared_storage_module.decode_pending_response_body(encoded) == payload


def test_pending_network_response_body_envelope_leaves_small_payload_raw() -> None:
    payload = b"small"

    encoded = shared_storage_module.encode_pending_response_body(payload, content_type="text/plain")

    assert encoded == payload
    assert shared_storage_module.decode_pending_response_body(encoded) == payload


def test_store_pending_network_response_moves_large_body_out_of_row(monkeypatch) -> None:
    payload = (b"<html><body>resource</body></html>" * 200)
    db = _FakeDb({PendingNetworkResponse: []})
    storage = MagicMock()
    storage.put_bytes.side_effect = lambda key, data, content_type=None: SimpleNamespace(
        storage_key=key,
        content_hash=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
    )
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage_module.request_method_codes, "get_or_create", lambda *args: 1)

    row = shared_storage_module.store_pending_network_response(
        db,
        url_id=12,
        url="https://cdn.example.com/resource.html",
        method_name="get",
        body=payload,
        content_type="text/html",
        status_code=200,
        headers={"content-type": "text/html"},
        source_capture_kind="get",
        source_capture_id=4,
    )

    assert row.body_bytes == b""
    assert row.body_storage_backend == "artifact-storage"
    assert row.body_storage_path.startswith("pending-network-responses/")
    assert row.body_digest == f"sha256:{hashlib.sha256(payload).hexdigest()}"
    assert row.body_compression_codec == "brotli"
    assert row.body_uncompressed_size == len(payload)
    assert row.body_compressed_size < len(payload)


def test_store_pending_network_response_writes_large_body_to_external_object(monkeypatch) -> None:
    payload = (b"<html><body>external pending resource</body></html>" * 200)
    digest = hashlib.sha256(payload).hexdigest()
    db = _FakeDb({PendingNetworkResponse: []})
    storage = MagicMock()
    storage.put_bytes.side_effect = lambda key, data, content_type=None: SimpleNamespace(
        storage_key=key,
        content_hash=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
    )
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage_module.request_method_codes, "get_or_create", lambda *args: 1)

    row = shared_storage_module.store_pending_network_response(
        db,
        url_id=12,
        url="https://cdn.example.com/resource.html",
        method_name="get",
        body=payload,
        content_type="text/html",
        status_code=200,
        headers={"content-type": "text/html"},
        source_capture_kind="get",
        source_capture_id=4,
    )

    assert row.body_bytes == b""
    assert row.body_storage_backend == "artifact-storage"
    assert row.body_storage_path.startswith("pending-network-responses/")
    assert row.body_storage_path.endswith(f"/{digest}.br")
    assert row.body_digest == f"sha256:{digest}"
    assert row.body_compression_codec == "brotli"
    assert row.body_uncompressed_size == len(payload)
    assert row.body_compressed_size < len(payload)
    assert row.body_storage_json["profile"] == "pending-network-response-external-body-object-v1"
    storage.put_bytes.assert_called_once()


def test_store_pending_network_response_prefers_brotli_for_text_body_when_available(monkeypatch) -> None:
    payload = (b"<html><main>text pending resource</main></html>" * 200)
    digest = hashlib.sha256(payload).hexdigest()
    db = _FakeDb({PendingNetworkResponse: []})
    storage = MagicMock()
    storage.put_bytes.side_effect = lambda key, data, content_type=None: SimpleNamespace(
        storage_key=key,
        content_hash=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
    )
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage_module.request_method_codes, "get_or_create", lambda *args: 1)
    monkeypatch.setattr(shared_storage_module, "_brotli_compress", gzip.compress)
    monkeypatch.setattr(shared_storage_module, "_brotli_decompress", gzip.decompress)

    row = shared_storage_module.store_pending_network_response(
        db,
        url_id=12,
        url="https://cdn.example.com/resource.html",
        method_name="get",
        body=payload,
        content_type="text/html",
        status_code=200,
        headers={"content-type": "text/html"},
        source_capture_kind="get",
        source_capture_id=4,
    )

    assert row.body_storage_path.endswith(f"/{digest}.br")
    assert row.body_compression_codec == "brotli"
    assert row.body_storage_json["codec_source"] == "brotli"
    stored_key, stored_bytes = storage.put_bytes.call_args.args[:2]
    assert stored_key.endswith(".br")
    assert gzip.decompress(stored_bytes) == payload


def test_store_pending_network_response_prefers_zstd_for_binary_body_when_available(monkeypatch) -> None:
    payload = (b"\x00\x01\x02\x03binary pending resource" * 300)
    digest = hashlib.sha256(payload).hexdigest()
    db = _FakeDb({PendingNetworkResponse: []})
    storage = MagicMock()
    storage.put_bytes.side_effect = lambda key, data, content_type=None: SimpleNamespace(
        storage_key=key,
        content_hash=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
    )
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage_module.request_method_codes, "get_or_create", lambda *args: 1)
    monkeypatch.setattr(shared_storage_module, "_zstd_compress", gzip.compress)
    monkeypatch.setattr(shared_storage_module, "_zstd_decompress", gzip.decompress)

    row = shared_storage_module.store_pending_network_response(
        db,
        url_id=12,
        url="https://cdn.example.com/resource.bin",
        method_name="get",
        body=payload,
        content_type="application/octet-stream",
        status_code=200,
        headers={"content-type": "application/octet-stream"},
        source_capture_kind="get",
        source_capture_id=4,
    )

    assert row.body_storage_path.endswith(f"/{digest}.zst")
    assert row.body_compression_codec == "zstd"
    assert row.body_storage_json["codec_source"] == "zstd"


def test_pending_network_response_body_reads_external_object_and_verifies_digest(monkeypatch) -> None:
    payload = b"console.log('external-pending-body');" * 200
    compressed = shared_storage_module.compress_pending_response_body_for_external_object(payload)
    storage = MagicMock()
    storage.get_bytes.return_value = compressed
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    row = SimpleNamespace(
        body_bytes=b"",
        body_storage_backend="artifact-storage",
        body_storage_path="pending-network-responses/0012/abcdef/example.gzip",
        body_digest=f"sha256:{hashlib.sha256(payload).hexdigest()}",
        body_compression_codec="gzip",
        body_uncompressed_size=len(payload),
        body_compressed_size=len(compressed),
        body_storage_json={"profile": "pending-network-response-external-body-object-v1"},
    )

    decoded = shared_storage_module.pending_network_response_body(row)

    assert decoded == payload
    storage.get_bytes.assert_called_once_with(row.body_storage_path)


def test_pending_network_response_body_decodes_brotli_and_zstd_external_objects(monkeypatch) -> None:
    payload = b"console.log('codec-specific-pending-body');" * 200
    compressed = gzip.compress(payload)
    storage = MagicMock()
    storage.get_bytes.return_value = compressed
    monkeypatch.setattr(shared_storage_module, "build_artifact_storage", lambda: storage)
    monkeypatch.setattr(shared_storage_module, "_brotli_decompress", gzip.decompress)
    monkeypatch.setattr(shared_storage_module, "_zstd_decompress", gzip.decompress)

    for codec in ("brotli", "zstd"):
        row = SimpleNamespace(
            body_bytes=b"",
            body_storage_backend="artifact-storage",
            body_storage_path=f"pending-network-responses/0012/abcdef/example.{codec}",
            body_digest=f"sha256:{hashlib.sha256(payload).hexdigest()}",
            body_compression_codec=codec,
            body_uncompressed_size=len(payload),
            body_compressed_size=len(compressed),
            body_storage_json={"profile": "pending-network-response-external-body-object-v1"},
        )

        assert shared_storage_module.pending_network_response_body(row) == payload


def test_pending_network_response_body_decodes_without_mutating_row() -> None:
    payload = b"console.log('pending-body');" * 200
    encoded = shared_storage_module.encode_pending_response_body(payload, content_type="application/javascript")
    row = SimpleNamespace(body_bytes=encoded)

    decoded = shared_storage_module.pending_network_response_body(row)

    assert decoded == payload
    assert row.body_bytes == encoded


def test_consume_pending_network_response_returns_decoded_body_without_rewriting_stored_payload(monkeypatch) -> None:
    payload = b"console.log('consumed-pending-body');" * 200
    encoded = shared_storage_module.encode_pending_response_body(payload, content_type="application/javascript")
    stored_row = PendingNetworkResponse(
        url_id=12,
        url="https://cdn.example.com/app.js",
        method_code=1,
        source_capture_kind="get",
        source_capture_id=4,
        body_bytes=encoded,
    )
    db = _FakeDb({PendingNetworkResponse: [stored_row]})
    monkeypatch.setattr(shared_storage_module, "get_or_create_url", lambda *args, **kwargs: SimpleNamespace(id=12))
    monkeypatch.setattr(shared_storage_module.request_method_codes, "get_or_create", lambda *args: 1)

    consumed = shared_storage_module.consume_pending_network_response(db, "https://cdn.example.com/app.js")

    assert consumed is not None
    assert consumed.body_bytes == payload
    assert stored_row.body_bytes == encoded
    assert stored_row.used_at is not None


def test_script_context_exposes_discovered_url_ingest_helper(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[object, str, str]] = []

    monkeypatch.setattr(
        "webarchiver.script_runtime.context.ingest_discovered_url",
        lambda *args: calls.append(args) or "url-row",
    )

    assert ctx.ingest_discovered_url("https://example.com/about", "get") == "url-row"
    assert calls == [(db, "https://example.com/about", "get")]


class _FakeQuery:
    def __init__(self, model, rows_by_model) -> None:
        self._model = model
        self._rows_by_model = rows_by_model
        self._filters = []

    def filter(self, *expressions):
        self._filters.extend(expressions)
        return self

    def order_by(self, *_expressions):
        return self

    def one_or_none(self):
        rows = self._rows_by_model[self._model]
        matches = [row for row in rows if all(_matches_expression(row, expression) for expression in self._filters)]
        if not matches:
            return None
        if len(matches) > 1:
            raise AssertionError(f"Expected one row for {self._model.__name__}, found {len(matches)}")
        return matches[0]


class _FakeDb:
    def __init__(self, rows_by_model) -> None:
        self._rows_by_model = rows_by_model
        self.added: list[object] = []
        self.flush_calls = 0

    def query(self, model):
        if model not in self._rows_by_model:
            raise AssertionError(f"Unexpected model query: {model}")
        return _FakeQuery(model, self._rows_by_model)

    def add(self, row) -> None:
        if getattr(row, "id", None) is None:
            row.id = len(self._rows_by_model[type(row)]) + 1
        self._rows_by_model[type(row)].append(row)
        self.added.append(row)

    def flush(self) -> None:
        self.flush_calls += 1


def test_script_context_records_topic_link_observation_url_ids() -> None:
    db = _FakeDb({TopicLinkObservation: [], TopicLinkEdge: []})
    ctx = ScriptContext(db=db, script_id=7)

    row = ctx.record_topic_link_observation(
        source_url_id=1,
        target_url_id=2,
        source_url="https://example.com/source",
        target_url="https://example.com/target",
        anchor_text="Topic anchor",
        surrounding_text="Topic anchor context",
        dom_region="main",
        score_json={"hit_score": 80},
    )

    assert row.source_url_id == 1
    assert row.target_url_id == 2
    assert row.source_url == "https://example.com/source"
    assert row.target_url == "https://example.com/target"
    assert db.flush_calls == 1


def test_script_context_records_compact_topic_link_edge_for_observation_url_ids() -> None:
    db = _FakeDb({TopicLinkObservation: [], TopicLinkEdge: []})
    ctx = ScriptContext(db=db, script_id=7)

    ctx.record_topic_link_observation(
        source_url_id=1,
        target_url_id=2,
        source_url="https://example.com/source",
        target_url="https://example.com/target",
        anchor_text="Topic anchor",
        surrounding_text="Topic anchor context",
        dom_region="main",
        score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
    )
    ctx.record_topic_link_observation(
        source_url_id=1,
        target_url_id=2,
        source_url="https://example.com/source",
        target_url="https://example.com/target",
        anchor_text="Topic anchor",
        surrounding_text="Topic anchor context",
        dom_region="main",
        score_json={"hit_score": 40, "scorer_version": "topic-link-rule-v2"},
    )

    edges = db._rows_by_model[TopicLinkEdge]
    assert len(edges) == 1
    assert edges[0].source_url_id == 1
    assert edges[0].target_url_id == 2
    assert edges[0].observation_count == 2
    assert edges[0].last_topic_score == 40
    assert edges[0].max_topic_score == 80
    assert edges[0].last_scorer_version == "topic-link-rule-v2"


def test_script_context_does_not_create_compact_edge_without_both_url_ids() -> None:
    db = _FakeDb({TopicLinkObservation: [], TopicLinkEdge: []})
    ctx = ScriptContext(db=db, script_id=7)

    ctx.record_topic_link_observation(
        source_url_id=None,
        target_url_id=2,
        source_url="https://example.com/source",
        target_url="https://example.com/target",
        anchor_text="Topic anchor",
        surrounding_text="Topic anchor context",
        dom_region="main",
        score_json={"hit_score": 80},
    )

    assert len(db._rows_by_model[TopicLinkObservation]) == 1
    assert db._rows_by_model[TopicLinkEdge] == []


def _matches_expression(row, expression) -> bool:
    operator_name = getattr(expression.operator, "__name__", None)
    column_name = getattr(expression.left, "name", None) or getattr(expression.left, "key", None)
    if column_name is None:
        raise AssertionError(f"Unsupported filter column: {expression}")
    actual = getattr(row, column_name)
    expected = _extract_expected_value(expression.right)
    if operator_name in {"eq", "is_"}:
        return actual == expected
    raise AssertionError(f"Unsupported filter operator: {operator_name}")


def _extract_expected_value(value):
    visit_name = getattr(value, "__visit_name__", None)
    if visit_name == "null":
        return None
    return getattr(value, "value", value)


def test_ingest_discovered_url_creates_url_without_scheduler_rows() -> None:
    from webarchiver.db.models import ApexDomain, FullDomain, RequestMethodCode, SchemeCode, Url

    rows_by_model = {
        ApexDomain: [],
        FullDomain: [],
        SchemeCode: [],
        RequestMethodCode: [],
        Url: [],
    }
    db = _FakeDb(rows_by_model)

    url_row = shared_storage_module.ingest_discovered_url(db, "https://example.com/about", "get")

    assert url_row.original_url == "https://example.com/about"
    assert url_row.path == "/about"
    assert url_row.first_seen_at is not None
    assert url_row.last_seen_at is not None
    assert rows_by_model[Url] == [url_row]
    assert db.flush_calls == 5
    assert [type(row).__name__ for row in db.added] == [
        "ApexDomain",
        "FullDomain",
        "SchemeCode",
        "RequestMethodCode",
        "Url",
    ]


def test_ingest_discovered_url_refreshes_last_seen_for_existing_url() -> None:
    from datetime import UTC, datetime

    from webarchiver.db.models import ApexDomain, FullDomain, RequestMethodCode, SchemeCode, Url

    scheme = SchemeCode(id=1, name="https")
    method = RequestMethodCode(id=2, name="get")
    apex = ApexDomain(id=3, apex_hostname="example.com")
    full = FullDomain(id=4, apex_domain_id=apex.id, subdomain=None)
    first_seen = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)
    existing = Url(
        id=5,
        full_domain_id=full.id,
        scheme_code=scheme.id,
        method_code=method.id,
        path="/about",
        original_url="https://example.com/about",
        first_seen_at=first_seen,
        last_seen_at=first_seen,
    )
    rows_by_model = {
        ApexDomain: [apex],
        FullDomain: [full],
        SchemeCode: [scheme],
        RequestMethodCode: [method],
        Url: [existing],
    }
    db = _FakeDb(rows_by_model)

    url_row = shared_storage_module.ingest_discovered_url(db, "https://example.com/about", "get")

    assert url_row is existing
    assert url_row.first_seen_at == first_seen
    assert url_row.last_seen_at is not None
    assert url_row.last_seen_at >= first_seen
    assert db.added == []
    assert db.flush_calls == 0


def test_url_table_keeps_discovery_timestamp_columns() -> None:
    from webarchiver.db.models import Base

    url_columns = set(Base.metadata.tables["urls"].columns.keys())

    assert "first_seen_at" in url_columns
    assert "last_seen_at" in url_columns
    assert "crawl_job_id" not in url_columns
    assert "frontier_status" not in url_columns
