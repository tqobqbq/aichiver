from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace

from scripts.system.baseline_script_base import BaselineCrawlerScript
from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture
from webarchiver.replay.render_context import RenderContext, RenderContextArtifactMissing, RenderContextNotFound
from webarchiver.replay.render_interpretation import build_render_context


@dataclass(slots=True)
class _FakeMissingContext:
    message: str


class _FakeQuery:
    def __init__(self, rows) -> None:
        self._rows = list(rows)
        self._filters = []

    def filter(self, *expressions, **kwargs):
        if kwargs:
            raise AssertionError(f"Unexpected keyword filters: {kwargs}")
        self._filters.extend(expressions)
        return self

    def one_or_none(self):
        matches = [row for row in self._rows if all(_matches_expression(row, expr) for expr in self._filters)]
        if not matches:
            return None
        if len(matches) > 1:
            raise AssertionError(f"Expected at most one row, found {len(matches)}")
        return matches[0]


class _FakeSession:
    def __init__(self, *, captures=(), post_captures=(), artifacts=(), content_type_codes=()) -> None:
        self._rows_by_model = {
            GetCapture: _as_rows(captures),
            PostCapture: _as_rows(post_captures),
            Artifact: _as_rows(artifacts),
            ContentTypeCode: _as_rows(content_type_codes),
        }

    def query(self, model):
        try:
            rows = self._rows_by_model[model]
        except KeyError as exc:
            raise AssertionError(f"Unexpected model query: {model}") from exc
        return _FakeQuery(rows)


class _FakeArtifactStorage:
    def __init__(self, payloads_by_key: dict[str, bytes]) -> None:
        self._payloads_by_key = payloads_by_key
        self.requested_keys: list[str] = []

    def get_bytes(self, key: str) -> bytes:
        self.requested_keys.append(key)
        try:
            return self._payloads_by_key[key]
        except KeyError as exc:
            raise FileNotFoundError(key) from exc


class _RootOnlyStorage:
    def __init__(self, root) -> None:
        self.root = root


def _as_rows(rows):
    if rows is None:
        return []
    if isinstance(rows, (list, tuple)):
        return list(rows)
    return [rows]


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


def _extract_expected_value(value) -> object:
    if hasattr(value, "value"):
        return value.value

    visit_name = getattr(value, "__visit_name__", None)
    if visit_name == "false":
        return False
    if visit_name == "true":
        return True

    raise AssertionError(f"Unsupported filter value: {value!r}")


def _make_capture(
    *,
    capture_id: int = 12,
    artifact_id: int | None = 34,
    final_url: str | None = "https://example.com/page",
    response_headers_json: dict | None = None,
    finished_at: datetime | None = None,
    content_type_code: int | None = None,
    is_deleted: bool = False,
):
    return SimpleNamespace(
        id=capture_id,
        artifact_id=artifact_id,
        final_url=final_url,
        response_headers_json=response_headers_json,
        finished_at=finished_at,
        content_type_code=content_type_code,
        is_deleted=is_deleted,
    )


def _make_post_capture(
    *,
    capture_id: int = 12,
    response_artifact_id: int | None = 56,
    final_url: str | None = "https://example.com/api",
    finished_at: datetime | None = None,
    content_type_code: int | None = None,
    is_deleted: bool = False,
):
    return SimpleNamespace(
        id=capture_id,
        response_artifact_id=response_artifact_id,
        request_body_id=45,
        final_url=final_url,
        finished_at=finished_at,
        content_type_code=content_type_code,
        is_deleted=is_deleted,
    )


def _make_artifact(
    *,
    artifact_id: int = 34,
    storage_path: str = "/tmp/example.html",
    content_type_code: int | None = None,
    is_deleted: bool = False,
):
    return SimpleNamespace(
        id=artifact_id,
        storage_path=storage_path,
        content_type_code=content_type_code,
        is_deleted=is_deleted,
    )




def _make_content_type_code(*, code_id: int, name: str):
    return SimpleNamespace(id=code_id, name=name)


def _make_render_context(
    *,
    capture_id: int = 1,
    final_url: str | None = "https://example.com/page",
    artifact_content_type: str | None = "text/html",
    decoded_html_or_text: str | None = "<html><body>Hello</body></html>",
    decode_ok: bool = True,
    decode_error_summary: str | None = None,
    is_html_like: bool = True,
    finished_at_iso: str | None = "2026-04-15T12:00:00+00:00",
    session_reuse_flag: bool = False,
) -> RenderContext:
    return RenderContext(
        capture_id=capture_id,
        capture_kind="get",
        final_url=final_url,
        artifact_id=7,
        artifact_storage_path="/tmp/page.html",
        artifact_content_type=artifact_content_type,
        decoded_html_or_text=decoded_html_or_text,
        decode_ok=decode_ok,
        decode_error_summary=decode_error_summary,
        is_html_like=is_html_like,
        finished_at_iso=finished_at_iso,
        session_reuse_flag=session_reuse_flag,
        provenance_label="render_view[get]",
    )


def test_render_context_fields_are_minimal_and_explicit() -> None:
    context = RenderContext(
        capture_id=12,
        capture_kind="get",
        final_url="https://example.com/page",
        artifact_id=34,
        artifact_storage_path="/tmp/example.html",
        artifact_content_type="text/html",
        decoded_html_or_text="<html>ok</html>",
        decode_ok=True,
        decode_error_summary=None,
        is_html_like=True,
        finished_at_iso="2026-04-15T12:00:00+00:00",
        session_reuse_flag=False,
        provenance_label="render_view[get]",
    )

    assert context.capture_id == 12
    assert context.capture_kind == "get"
    assert context.artifact_id == 34
    assert context.decode_ok is True
    assert context.is_html_like is True
    assert context.provenance_label == "render_view[get]"


def test_build_post_render_context_reads_response_artifact_not_same_id_get(monkeypatch) -> None:
    get_capture = _make_capture(capture_id=12, artifact_id=34)
    post_capture = _make_post_capture(
        capture_id=12,
        response_artifact_id=56,
        finished_at=datetime(2026, 4, 15, 12, 0, tzinfo=UTC),
        content_type_code=81,
    )
    get_artifact = _make_artifact(artifact_id=34, storage_path="get-artifacts/get.html")
    response_artifact = _make_artifact(artifact_id=56, storage_path="post-artifacts/response.html")
    storage = _FakeArtifactStorage(
        {
            get_artifact.storage_path: b"<html><body>wrong GET</body></html>",
            response_artifact.storage_path: b"<html><body>POST response</body></html>",
        }
    )
    db_session = _FakeSession(
        captures=[get_capture],
        post_captures=[post_capture],
        artifacts=[get_artifact, response_artifact],
        content_type_codes=[_make_content_type_code(code_id=81, name="text/html")],
    )
    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage)

    context = build_render_context(db_session, capture_id=12, capture_kind="post")

    assert isinstance(context, RenderContext)
    assert storage.requested_keys == [response_artifact.storage_path]
    assert context.capture_kind == "post"
    assert context.artifact_id == response_artifact.id
    assert context.decoded_html_or_text == "<html><body>POST response</body></html>"
    # POST request identity is independent from transport/session provenance.
    assert context.session_reuse_flag is False
    assert context.provenance_label == "render_view[post]"


def test_build_render_context_reads_artifact_via_storage_and_prefers_persisted_content_type(monkeypatch) -> None:
    capture = _make_capture(
        finished_at=datetime(2026, 4, 15, 12, 0, tzinfo=UTC),
        response_headers_json={"content-type": "text/plain; charset=utf-8"},
        content_type_code=81,
    )
    artifact = _make_artifact(storage_path="get-artifacts/ab/example.html", content_type_code=81)
    storage = _FakeArtifactStorage({artifact.storage_path: b"<html><body>Hello</body></html>"})
    db_session = _FakeSession(
        captures=[_make_capture(capture_id=99, artifact_id=77), capture],
        artifacts=[_make_artifact(artifact_id=77, storage_path="get-artifacts/other.bin"), artifact],
        content_type_codes=[_make_content_type_code(code_id=81, name="text/html")],
    )

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    context = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(context, RenderContext)
    assert storage.requested_keys == [artifact.storage_path]
    assert context.capture_id == capture.id
    assert context.capture_kind == "get"
    assert context.final_url == "https://example.com/page"
    assert context.artifact_id == artifact.id
    assert context.artifact_storage_path == artifact.storage_path
    assert context.artifact_content_type == "text/html"
    assert context.decoded_html_or_text == "<html><body>Hello</body></html>"
    assert context.decode_ok is True
    assert context.decode_error_summary is None
    assert context.is_html_like is True
    assert context.finished_at_iso == "2026-04-15T12:00:00+00:00"
    assert context.session_reuse_flag is False
    assert context.provenance_label == "render_view[get]"


def test_build_render_context_returns_capture_not_found_for_deleted_target_capture() -> None:
    db_session = _FakeSession(
        captures=[
            _make_capture(capture_id=12, artifact_id=34),
            _make_capture(capture_id=999999, artifact_id=35, is_deleted=True),
        ]
    )

    result = build_render_context(db_session, capture_id=999999)

    assert isinstance(result, RenderContextNotFound)
    assert result.kind == "capture_not_found"
    assert result.message == "Capture not found."


def test_build_render_context_returns_artifact_missing_when_matching_artifact_is_deleted(monkeypatch) -> None:
    capture = _make_capture(capture_id=12, artifact_id=34)
    storage = _FakeArtifactStorage(
        {
            "get-artifacts/deleted.html": b"<html>deleted</html>",
            "get-artifacts/other.html": b"<html>other</html>",
        }
    )
    db_session = _FakeSession(
        captures=[capture],
        artifacts=[
            _make_artifact(artifact_id=34, storage_path="get-artifacts/deleted.html", is_deleted=True),
            _make_artifact(artifact_id=35, storage_path="get-artifacts/other.html"),
        ],
    )

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    result = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(result, RenderContextArtifactMissing)
    assert result.message == "Artifact not found."
    assert result.provenance_label == "render_view[get]"
    assert storage.requested_keys == []


def test_build_render_context_returns_artifact_missing_when_storage_object_is_gone(monkeypatch) -> None:
    capture = _make_capture(response_headers_json={"content-type": "text/html"})
    artifact = _make_artifact(storage_path="get-artifacts/missing.html")
    storage = _FakeArtifactStorage({})
    db_session = _FakeSession(captures=[capture], artifacts=[artifact])

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    result = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(result, RenderContextArtifactMissing)
    assert result.message == f"Artifact path not found: {artifact.storage_path}"
    assert result.provenance_label == "render_view[get]"
    assert storage.requested_keys == [artifact.storage_path]


def test_build_render_context_requires_storage_read_interface(monkeypatch, tmp_path) -> None:
    capture = _make_capture(response_headers_json={"content-type": "text/html"})
    artifact = _make_artifact(storage_path="get-artifacts/page.html")
    storage_root = tmp_path / "artifacts"
    artifact_path = storage_root / artifact.storage_path
    artifact_path.parent.mkdir(parents=True)
    artifact_path.write_bytes(b"<html><body>fallback should not be used</body></html>")
    db_session = _FakeSession(captures=[capture], artifacts=[artifact])

    monkeypatch.setattr(
        "webarchiver.replay.render_interpretation.build_artifact_storage",
        lambda: _RootOnlyStorage(storage_root),
        raising=False,
    )

    try:
        build_render_context(db_session, capture_id=capture.id)
    except RuntimeError as exc:
        assert "get_bytes" in str(exc)
    else:
        raise AssertionError("expected render context to require storage.get_bytes")


def test_build_render_context_normalizes_decode_failure(monkeypatch) -> None:
    capture = _make_capture(
        final_url="https://example.com/file",
        response_headers_json={"content-type": "application/octet-stream"},
    )
    artifact = _make_artifact(storage_path="get-artifacts/binary.bin")
    storage = _FakeArtifactStorage({artifact.storage_path: b"\xff\xfe\x00\x80"})
    db_session = _FakeSession(captures=[capture], artifacts=[artifact])

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    context = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(context, RenderContext)
    assert context.capture_id == capture.id
    assert context.decode_ok is False
    assert context.decoded_html_or_text is None
    assert context.decode_error_summary == "utf-8 decode failed"
    assert context.artifact_content_type == "application/octet-stream"
    assert context.is_html_like is False
    assert storage.requested_keys == [artifact.storage_path]


def test_build_render_context_decodes_shift_jis_text_html_via_header_charset(monkeypatch) -> None:
    # Real-world case: Japanese fc2 site sends `Content-Type: text/html; charset=Shift_JIS`.
    # The page body cannot be UTF-8 decoded but is valid Shift_JIS.
    payload = "<html><head><title>いろいろ</title></head><body>本文</body></html>".encode("shift_jis")
    capture = _make_capture(
        final_url="http://zentan.example.jp/menu.html",
        response_headers_json={"content-type": "text/html; charset=Shift_JIS"},
    )
    artifact = _make_artifact(storage_path="get-artifacts/jp-page.html")
    storage = _FakeArtifactStorage({artifact.storage_path: payload})
    db_session = _FakeSession(captures=[capture], artifacts=[artifact])

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    context = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(context, RenderContext)
    assert context.decode_ok is True
    assert context.decoded_html_or_text is not None
    assert "いろいろ" in context.decoded_html_or_text
    assert context.is_html_like is True
    assert context.decode_error_summary is None


def test_build_render_context_decodes_shift_jis_via_meta_charset_when_header_missing(monkeypatch) -> None:
    # Header lacks charset but the document declares it via a <meta charset="..."> tag.
    payload = (
        '<html><head><meta charset="shift_jis"><title>テスト</title></head>'
        "<body>こんにちは</body></html>"
    ).encode("shift_jis")
    capture = _make_capture(
        final_url="http://example.jp/page.html",
        response_headers_json={"content-type": "text/html"},
    )
    artifact = _make_artifact(storage_path="get-artifacts/meta-jp.html")
    storage = _FakeArtifactStorage({artifact.storage_path: payload})
    db_session = _FakeSession(captures=[capture], artifacts=[artifact])

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    context = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(context, RenderContext)
    assert context.decode_ok is True
    assert "テスト" in (context.decoded_html_or_text or "")
    assert context.is_html_like is True


def test_build_render_context_skips_encoding_fallbacks_for_binary_content_type(monkeypatch) -> None:
    # cp1252-decodable bytes that would yield garbage text if we tried fallbacks;
    # for an octet-stream content type we must NOT attempt non-utf-8 decodings,
    # preserving the pre-charset-detection behavior.
    capture = _make_capture(
        final_url="https://example.com/blob.bin",
        response_headers_json={"content-type": "application/octet-stream"},
    )
    artifact = _make_artifact(storage_path="get-artifacts/blob.bin")
    storage = _FakeArtifactStorage({artifact.storage_path: b"\x80\x90\xa0\xb0"})
    db_session = _FakeSession(captures=[capture], artifacts=[artifact])

    monkeypatch.setattr("webarchiver.replay.render_interpretation.build_artifact_storage", lambda: storage, raising=False)

    context = build_render_context(db_session, capture_id=capture.id)

    assert isinstance(context, RenderContext)
    assert context.decode_ok is False
    assert context.decoded_html_or_text is None
    assert context.decode_error_summary == "utf-8 decode failed"


def test_baseline_render_returns_html_like_document_without_wrapper(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text="<!doctype html><html><body class='raw'><main>Hello</main></body></html>",
            is_html_like=True,
        ),
    )

    html = script.render_view(1)

    assert html == "<!doctype html><html><body class='raw'><main>Hello</main></body></html>"
    assert "render_view[get]" not in html



def test_baseline_render_html_like_output_does_not_support_legacy_body_replace_contract(monkeypatch) -> None:
    class _LegacyBannerScript(BaselineCrawlerScript):
        def render_view(self, capture_id: int) -> str:
            html = super().render_view(capture_id)
            banner = "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>Legacy banner</div>"
            return html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html

    script = _LegacyBannerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text="<!doctype html><html><body class='raw'><main>Hello</main></body></html>",
            is_html_like=True,
        ),
    )

    html = script.render_view(1)

    assert html == "<!doctype html><html><body class='raw'><main>Hello</main></body></html>"
    assert "Legacy banner" not in html
    assert "<body class='raw'>" in html
    assert "<main>Hello</main>" in html
    assert "render_view[get]" not in html



def test_generated_template_body_replace_logic_becomes_noop_for_html_like_output() -> None:
    html = "<!doctype html><html><body class='raw'><main>Hello</main></body></html>"
    banner = "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>Legacy banner</div>"

    rendered = html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html

    assert rendered == html
    assert "Legacy banner" not in rendered



def test_example_com_style_body_replace_logic_becomes_noop_for_html_like_output() -> None:
    html = "<!doctype html><html><body class='raw'><main>Hello</main></body></html>"
    badge = "<div style='background:#0b3d91;color:#fff;padding:8px;font-family:sans-serif'>example.com specialized script</div>"

    rendered = html.replace('<html><body>', f'<html><body>{badge}', 1) if '<html><body>' in html else html

    assert rendered == html
    assert "example.com specialized script" not in rendered
    assert "<body class='raw'>" in rendered
    assert "<main>Hello</main>" in rendered



def test_html_like_output_preserves_original_document_shape(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text="<!doctype html><html><body class='raw'><main>Hello</main></body></html>",
            is_html_like=True,
        ),
    )

    html = script.render_view(1)

    assert html.count("<html") == 1
    assert html.count("<body") == 1
    assert html.startswith("<!doctype html><html><body class='raw'>")
    assert html.endswith("</body></html>")
    assert "<main>Hello</main>" in html
    assert "render_view[get]" not in html



def test_legacy_banner_prepend_contract_no_longer_applies_to_html_like_output(monkeypatch) -> None:
    class _LegacyBannerScript(BaselineCrawlerScript):
        def render_view(self, capture_id: int) -> str:
            html = super().render_view(capture_id)
            banner = "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>Legacy banner</div>"
            return html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html

    script = _LegacyBannerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text="<!doctype html><html><body class='raw'><main>Hello</main></body></html>",
            is_html_like=True,
        ),
    )

    html = script.render_view(1)

    assert html == "<!doctype html><html><body class='raw'><main>Hello</main></body></html>"
    assert "Legacy banner" not in html
    assert "render_view[get]" not in html
    assert "<main>Hello</main>" in html
    assert "<body class='raw'>" in html



def test_render_context_html_like_path_does_not_wrap_or_augment_document(monkeypatch) -> None:
    script = BaselineCrawlerScript()
    original = "<!doctype html><html><body class='raw'><main>Hello</main></body></html>"

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text=original,
            is_html_like=True,
        ),
    )

    html = script.render_view(1)

    assert html == original
    assert "render_view[get]" not in html
    assert html.count("<html") == 1
    assert html.count("<body") == 1



def test_render_context_non_html_preview_still_uses_shell_and_banner(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text="plain text body",
            is_html_like=False,
        ),
    )

    html = script.render_view(1)

    assert html.startswith("<html><body>")
    assert "render_view[get]" in html
    assert "<pre>plain text body</pre>" in html



def test_render_context_decode_failure_still_uses_shell_and_banner(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text=None,
            decode_ok=False,
            decode_error_summary="utf-8 decode failed",
            is_html_like=False,
        ),
    )

    html = script.render_view(1)

    assert html.startswith("<html><body>")
    assert "render_view[get]" in html
    assert "<pre>utf-8 decode failed</pre>" in html



def test_not_found_message_path_still_uses_shell(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: RenderContextNotFound(kind="capture_not_found", message="Capture not found."),
    )

    html = script.render_view(1)

    assert html == "<html><body><pre>Capture not found.</pre></body></html>"



def test_artifact_missing_message_path_still_uses_shell(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: RenderContextArtifactMissing(
            message="Artifact path not found: get-artifacts/missing.html",
            provenance_label="render_view[get]",
        ),
    )

    html = script.render_view(1)

    assert html == "<html><body><pre>Artifact path not found: get-artifacts/missing.html</pre></body></html>"



def test_baseline_render_preserves_non_html_preview_fallback(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text="plain text body",
            is_html_like=False,
        ),
    )

    html = script.render_view(1)

    assert html.startswith("<html><body>")
    assert "render_view[get]" in html
    assert "<pre>plain text body</pre>" in html



def test_baseline_render_preserves_decode_failure_fallback(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            decoded_html_or_text=None,
            decode_ok=False,
            decode_error_summary="utf-8 decode failed",
            is_html_like=False,
        ),
    )

    html = script.render_view(1)

    assert html.startswith("<html><body>")
    assert "render_view[get]" in html
    assert "<pre>utf-8 decode failed</pre>" in html



def test_baseline_render_returns_standard_not_found_from_context(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: RenderContextNotFound(kind="capture_not_found", message="Capture not found."),
    )

    html = script.render_view(1)

    assert html == "<html><body><pre>Capture not found.</pre></body></html>"



def test_baseline_render_wraps_non_html_preview_in_preformatted_shell(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            artifact_content_type="text/plain",
            decoded_html_or_text="headline\nbody",
            is_html_like=False,
        ),
    )

    html = script.render_view(1)

    assert html == (
        "<html><body>"
        "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
        "render_view[get] — https://example.com/page — 2026-04-15T12:00:00+00:00"
        "</div>"
        "<pre>headline\nbody</pre>"
        "</body></html>"
    )



def test_baseline_render_shows_decode_failure_summary(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _make_render_context(
            capture_id=capture_id,
            artifact_content_type="application/octet-stream",
            decoded_html_or_text=None,
            decode_ok=False,
            decode_error_summary="utf-8 decode failed",
            is_html_like=False,
        ),
    )

    html = script.render_view(1)

    assert html == (
        "<html><body>"
        "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
        "render_view[get] — https://example.com/page — 2026-04-15T12:00:00+00:00"
        "</div>"
        "<pre>utf-8 decode failed</pre>"
        "</body></html>"
    )



def test_baseline_render_returns_standard_not_found(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: RenderContextNotFound(kind="capture_not_found", message="Capture not found."),
    )

    html = script.render_view(1)

    assert html == "<html><body><pre>Capture not found.</pre></body></html>"



def test_baseline_render_accepts_message_only_missing_result(monkeypatch) -> None:
    script = BaselineCrawlerScript()

    monkeypatch.setattr(
        "scripts.system.baseline_script_base.SessionLocal",
        lambda: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(
        "scripts.system.baseline_script_base.build_render_context",
        lambda db, capture_id: _FakeMissingContext(message="Artifact not found."),
    )

    html = script.render_view(1)

    assert html == "<html><body><pre>Artifact not found.</pre></body></html>"
