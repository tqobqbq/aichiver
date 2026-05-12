from datetime import UTC, datetime
from types import SimpleNamespace

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, Url
from webarchiver.search.indexing import build_search_document


def test_build_search_document_joins_non_empty_parts() -> None:
    value = build_search_document("Title", None, "Body text")
    assert value == "Title\nBody text"


def test_build_capture_search_document_combines_indexed_fields() -> None:
    from webarchiver.search.indexing import build_capture_search_document

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    result = build_capture_search_document(
        capture_kind="get",
        capture_id=7,
        url_id=4,
        captured_at=captured_at,
        final_url="https://example.com/thread/1",
        original_url="https://example.com/source",
        http_status=200,
        fields={
            "status": "completed",
            "last_http_status": "503",
            "last_error_kind": "TimeoutError",
            "response_body": "needle phrase",
        },
    )

    assert result == {
        "capture_kind": "get",
        "capture_id": 7,
        "url_id": 4,
        "captured_at": captured_at,
        "final_url": "https://example.com/thread/1",
        "original_url": "https://example.com/source",
        "http_status": 200,
        "document": "\n".join(
            [
                "https://example.com/thread/1",
                "https://example.com/source",
                "200",
                "completed",
                "503",
                "TimeoutError",
                "needle phrase",
            ]
        ),
        "indexed_fields_json": {
            "final_url": "https://example.com/thread/1",
            "original_url": "https://example.com/source",
            "http_status": 200,
            "status": "completed",
            "last_http_status": "503",
            "last_error_kind": "TimeoutError",
            "response_body": "needle phrase",
        },
        "content_hash": None,
    }


class _FakeQuery:
    def __init__(self, rows: list[object], one: object | None = None) -> None:
        self._rows = rows
        self._one = one

    def filter(self, *args: object) -> "_FakeQuery":
        return self

    def order_by(self, *args: object) -> "_FakeQuery":
        return self

    def limit(self, value: int) -> "_FakeQuery":
        return self

    def all(self) -> list[object]:
        return self._rows

    def one_or_none(self) -> object | None:
        return self._one


class _FakeDb:
    def __init__(self, rows_by_model: dict[type, list[object]]) -> None:
        self._rows_by_model = rows_by_model
        self.added: list[object] = []
        self.flushed = False

    def query(self, model: type) -> _FakeQuery:
        if model is CaptureSearchDocument:
            return _FakeQuery([], one=None)
        return _FakeQuery(self._rows_by_model.get(model, []))

    def add(self, row: object) -> None:
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True


class _FakeStorage:
    def __init__(self, payloads_by_key: dict[str, bytes]) -> None:
        self.payloads_by_key = payloads_by_key

    def get_bytes(self, key: str) -> bytes:
        return self.payloads_by_key[key]


def test_rebuild_capture_search_documents_persists_get_capture_document() -> None:
    from webarchiver.search.indexing import rebuild_capture_search_documents

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(
        id=4,
        original_url="https://example.com/source",
        last_http_status=None,
        last_error_kind=None,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/99.html",
        content_hash="a" * 64,
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [url], GetArtifact: [artifact]})
    storage = _FakeStorage({"get-artifacts/99.html": b"<html>needle phrase</html>"})

    result = rebuild_capture_search_documents(db, storage=storage, limit=10)

    assert result == {"indexed_count": 1, "limit": 10}
    assert len(db.added) == 1
    indexed = db.added[0]
    assert isinstance(indexed, CaptureSearchDocument)
    assert indexed.capture_kind == "get"
    assert indexed.capture_id == 7
    assert indexed.original_url == "https://example.com/source"
    assert "needle phrase" in indexed.document
    assert indexed.indexed_fields_json["response_body"] == "<html>needle phrase</html>"
    assert indexed.content_hash == "a" * 64
    assert db.flushed is True
