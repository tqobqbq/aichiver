import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai.codec_governance import derive_codec_meta
from webarchiver.site_ai.template_tree import induce
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from scripts.system.site_script_base import SiteScript


def _shop(i):
    return (f'<html><body><main><div class="product"><h1>Item {i}</h1>'
            f'<p class="price">${10 + i}.00</p></div></main></body></html>')


def _codec_package(tmp_path: Path) -> Path:
    """A minimal package dir whose codec carries a derived codec extraction schema."""
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")
    pkg = tmp_path / "7"
    pkg.mkdir(parents=True)
    (pkg / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    (pkg / "0.codec.html").write_text(to_codec_html(t), encoding="utf-8")
    return pkg


def _script(pkg: Path) -> SiteScript:
    s = SiteScript()
    s.package_dir = str(pkg)
    s.script_provenance_path = str(pkg / "0.py")
    s.codec_records = True
    return s


def _capture(html: str, url: str):
    return SimpleNamespace(html=html, text_content=None, raw_bytes=None, final_url=url)


def _raw_capture(raw: bytes, url: str):
    return SimpleNamespace(html=None, text_content=None, raw_bytes=raw, final_url=url)


class _FakeDb:
    def __init__(self) -> None:
        self._next_id = 100

    def add(self, obj) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = self._next_id
            self._next_id += 1

    def flush(self) -> None:
        pass


class _FakeScriptContext:
    def __init__(self, *, script_id: int) -> None:
        self.script_id = script_id
        self.db = _FakeDb()
        self.ensured: list[tuple[str, object]] = []
        self.written: list[tuple[str, list[dict]]] = []

    def get_or_create_url(self, url: str):
        return SimpleNamespace(id=1, url=url)

    def store_artifact(self, payload: bytes, content_type: str):
        assert payload
        return SimpleNamespace(id=7, content_type=content_type)

    def ensure_custom_table(self, name: str, columns):
        self.ensured.append((name, columns))
        return {"status": "skipped"}

    def write_custom_rows(self, name: str, rows):
        saved = list(rows)
        self.written.append((name, saved))
        return {"status": "written", "written": len(saved)}


def test_codec_engine_record_view_extracts_via_codec(tmp_path):
    pkg = _codec_package(tmp_path)
    rec = _script(pkg).site_ai_record_view(
        script_id=1, url="https://shop.example/p/99", artifact_id=7,
        capture_result=_capture(_shop(99), "https://shop.example/p/99"),
    )
    assert rec["source_url"] == "https://shop.example/p/99"
    assert rec["h1"] == "Item 99" and rec["price"] == "$109.00"   # record built by the codec engine
    assert rec["artifact_refs"]["useful_payload"]["artifact_id"] == 7
    assert rec["_codec_quality"]["residual_bytes"] >= 0
    assert "unexplained_bytes" in rec["_codec_quality"]


def test_codec_engine_record_view_preserves_empty_containers(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    tree = Template(parts=[
        "<main><h1>",
        Hole(field="title"),
        "</h1>",
        Hole(field="promo", kind="opt", body=Template(parts=['<aside class="promo">Sale</aside>'])),
        "<ul>",
        Hole(
            field="items",
            kind="iter",
            item=Template(parts=["<li>", Hole(field="item"), "</li>"]),
            count=(0, 0, 9),
        ),
        "</ul></main>",
    ])
    (pkg / "0.codec.html").write_text(to_codec_html(tree), encoding="utf-8")

    rec = _script(pkg).site_ai_record_view(
        script_id=1,
        url="https://shop.example/p/empty",
        artifact_id=7,
        capture_result=_capture(
            '<main><h1>Boot</h1><aside class="promo">Sale</aside><ul></ul></main>',
            "https://shop.example/p/empty",
        ),
    )

    assert rec["promo"] == {}
    assert rec["items"] == []


def test_codec_engine_raw_bytes_fallback_does_not_ignore_invalid_utf8(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    tree = Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])
    (pkg / "0.codec.html").write_text(to_codec_html(tree), encoding="utf-8")

    rec = _script(pkg).site_ai_record_view(
        script_id=1,
        url="https://shop.example/raw",
        artifact_id=7,
        capture_result=_raw_capture(b"<main><h1>\xff</h1></main>", "https://shop.example/raw"),
    )

    assert rec["title"] == "\udcff"


def test_site_script_reloads_routed_codec_after_draft_edit(tmp_path):
    from webarchiver.site_ai.codec_loader import clear_codec_source_cache
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache

    pkg = tmp_path / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    codec = pkg / "0.codec.html"
    codec.write_text(to_codec_html(Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])), encoding="utf-8")
    script = _script(pkg)

    first = script.site_ai_record_view(
        script_id=1,
        url="https://shop.example/p/1",
        artifact_id=7,
        capture_result=_capture("<main><h1>Old</h1></main>", "https://shop.example/p/1"),
    )
    assert first["title"] == "Old"

    codec.write_text(to_codec_html(Template(parts=["<main><h2>", Hole(field="title"), "</h2></main>"])), encoding="utf-8")
    clear_codec_source_cache()
    clear_plan_cache()

    second = script.site_ai_record_view(
        script_id=1,
        url="https://shop.example/p/2",
        artifact_id=8,
        capture_result=_capture("<main><h2>New</h2></main>", "https://shop.example/p/2"),
    )

    assert second["title"] == "New"


def test_codec_engine_record_view_rejects_drift_before_storing_record(tmp_path):
    import pytest

    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    pkg = _codec_package(tmp_path)
    script = _script(pkg)

    with pytest.raises(SiteAiAssertionError, match="codec structural assert failed") as exc:
        script.site_ai_record_view(
            script_id=1,
            url="https://shop.example/login",
            artifact_id=7,
            capture_result=_capture("<html><body><form><input type='password'></form></body></html>", "https://shop.example/login"),
        )

    assert exc.value.failure_kind == "structure_assert_fail"
    assert script._last_codec_assert["status"] == "route_mismatch"


def test_platform_fake_db_fallback_reuses_script_codec_assert_without_rerunning(monkeypatch):
    from webarchiver.application.script_execution_types import ScriptExecutionResult
    from webarchiver.site_ai import execution_assertions
    from webarchiver.site_ai import execution as execution_mod

    stored: dict[str, object] = {}

    def fake_store(_db, **kwargs):
        stored["records"] = kwargs["records"]

    monkeypatch.setattr(execution_mod, "store_record_views", fake_store)
    monkeypatch.setattr(execution_mod, "render_site_package_url", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(execution_mod, "assert_render_contains_record", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(execution_mod, "assert_artifact_refs", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(execution_assertions, "artifact_exists", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        execution_assertions,
        "assert_codec_structure",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("codec reran")),
    )

    package = SimpleNamespace(id=11, package_path="/tmp/pkg")
    contract = SimpleNamespace(
        meta=SimpleNamespace(extraction_engine="codec"),
        record_identity=SimpleNamespace(url_to_record_cardinality="one"),
    )
    result = ScriptExecutionResult(
        script_path="/tmp/pkg/0.py",
        capture_id=1,
        capture_kind="get",
        script_id=5,
        result={
            "record_view": {"source_url": "https://shop.example/p/1", "h1": "Item 1"},
            "_site_ai_assert_html": "<html>should not be rechecked</html>",
            "_site_ai_codec_assert": {
                "status": "ok",
                "drift": [],
                "residual_breakdown": {"unexplained_bytes": 0, "declared_bytes": 3},
                "quality": {"residual_bytes": 3},
            },
        },
    )

    records = execution_mod.store_site_ai_result(
        SimpleNamespace(),
        url="https://shop.example/p/1",
        package=package,
        contract=contract,
        result=result,
        stage="staging",
        staging_run_id="run",
        route_name="0",
        script_id=5,
        script_path="/tmp/pkg/0.py",
        artifact_storage_factory=lambda: None,
    )

    assert records == [{
        "source_url": "https://shop.example/p/1",
        "h1": "Item 1",
        "_codec_quality": {"residual_bytes": 3, "unexplained_bytes": 0, "declared_bytes": 3},
    }]
    assert stored["records"] == records
    assert "_site_ai_codec_assert" not in result.result


def test_platform_uses_raw_html_fallback_when_capture_artifact_is_derived_json(
    tmp_path,
    monkeypatch,
):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from webarchiver.db.session import Base
    from webarchiver.site_ai import execution_assertions

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    seen: dict[str, object] = {}

    class _AssertResult:
        def to_json(self):
            return {"status": "ok", "drift": [], "extracted": {"title": "Item"}}

    monkeypatch.setattr(
        execution_assertions,
        "capture_artifact_ref",
        lambda *_args, **_kwargs: (
            object(),
            7,
            "application/json; profile=webarchiver.site-ai-useful-artifact-v1",
        ),
    )
    monkeypatch.setattr(execution_assertions, "load_codec", lambda *_args, **_kwargs: object())

    def assert_extract(_codec, html):
        seen["html"] = html
        return _AssertResult()

    monkeypatch.setattr(execution_assertions, "assert_extract", assert_extract)
    try:
        result = execution_assertions.assert_codec_capture(
            db,
            url="https://shop.example/p/1",
            package=SimpleNamespace(id=1, package_path=str(tmp_path)),
            capture_kind="get",
            capture_id=9,
            script_path="0.py",
            artifact_storage_factory=lambda: (_ for _ in ()).throw(
                AssertionError("derived artifact must not be decoded as HTML")
            ),
            fallback_html="<html><h1>Item</h1></html>",
        )
    finally:
        db.close()
        engine.dispose()

    assert seen["html"] == "<html><h1>Item</h1></html>"
    assert result["status"] == "ok"


def test_record_json_preserves_only_codec_quality_private_field():
    from webarchiver.site_ai.records import _record_json

    stored = _record_json({
        "source_url": "https://shop.example/p/1",
        "title": "Item 1",
        "_codec_quality": {"unexplained_bytes": 0},
        "_field_sources": {"title": "h1"},
        "_private": "drop",
    })

    assert stored == {
        "source_url": "https://shop.example/p/1",
        "title": "Item 1",
        "_codec_quality": {"unexplained_bytes": 0},
    }


def test_site_script_requires_a_routed_codec_instead_of_legacy_extraction(tmp_path):
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    s = _script(pkg)

    with pytest.raises(SiteAiAssertionError, match="missing a routed codec") as exc:
        s.site_ai_record_view(
            script_id=1,
            url="https://shop.example/p/1",
            artifact_id=7,
            capture_result=_capture(_shop(1), "https://shop.example/p/1"),
        )

    assert exc.value.failure_kind == "structure_assert_fail"
    assert exc.value.evidence["status"] == "codec_missing"


def test_derive_codec_meta_preserves_codec_contract_fields():
    t = Template(
        parts=[
            "<h1>", Hole(field="title"), "</h1>",
            '<input name="csrf" value="', Hole(field="csrf", volatile=True), '">',
            '<a href="/p/', Hole(field="slug", derive=["slugify", {"field": "title"}]), '">Reviews</a>',
            '<div class="ad">', Hole(field="ad_slot", default=True), "</div>",
        ],
        meta={
            "record_asserts": [{"assert": "equal", "fields": ["title", "json.title"], "tol": "normalized"}],
            "runtime_asserts": {"body_not_empty": False, "render_must_include": ["title"]},
            "derives": {"slug": {"match": "normalized", "on_fail": "warn"}},
            "volatiles": {"csrf": {"type": "string", "charset": "hex", "min_len": 16}},
            "defaults": {"ad_slot": ""},
            "schema_migration": {"renamed": {"name": "title"}},
        },
    )

    meta = derive_codec_meta(t, apex_hostname="shop.example")
    assert "csrf" not in meta["record_schema"]["required_fields"]
    assert "csrf" not in meta["semantic_policy"]["useful_data"]
    assert meta["record_asserts"][0]["assert"] == "equal"
    assert meta["runtime_asserts"]["render_must_include"] == ["title"]
    assert meta["derives"]["slug"] == {
        "fn": ["slugify", {"field": "title"}],
        "match": "normalized",
        "on_fail": "warn",
    }
    assert meta["volatiles"]["csrf"]["min_len"] == 16
    assert meta["defaults"] == {"ad_slot": ""}
    assert meta["schema_migration"]["renamed"] == {"name": "title"}


def test_codec_governance_accepts_and_round_trips_runtime_enrichment() -> None:
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.codec import from_codec_html

    template = Template(
        parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title", "body"],
                "optional_fields": ["media"],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title", "body", "media"]},
            "runtime_enrichment": {"fields": ["body", "media"]},
            "runtime_asserts": {
                "body_not_empty": True,
                "render_must_include": ["title", "body", "media"],
            },
        },
    )

    prepared = prepare_codec_template(template, apex_hostname="example.com")
    source = to_codec_html(prepared)
    parsed = from_codec_html(source)

    assert parsed.meta["runtime_enrichment"] == {"fields": ["body", "media"]}
    assert to_codec_html(parsed) == source


@pytest.mark.parametrize(
    ("runtime_fields", "message"),
    [
        (["title"], "overlap codec-owned fields"),
        (["body"], "absent from record_schema"),
    ],
)
def test_codec_governance_rejects_invalid_runtime_enrichment(
    runtime_fields: list[str],
    message: str,
) -> None:
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.errors import SitePackageError

    template = Template(
        parts=["<h1>", Hole(field="title"), "</h1>"],
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title"]},
            "runtime_enrichment": {"fields": runtime_fields},
        },
    )

    with pytest.raises(SitePackageError, match=message):
        prepare_codec_template(template, apex_hostname="example.com")


def test_codec_merge_keeps_runtime_fields_and_discards_unverified_codec_values() -> None:
    from webarchiver.site_ai.execution_assertions import records_with_codec_extraction

    records = [
        {
            "source_url": "https://example.com/a",
            "title": "unverified script title",
            "summary": "unverified optional codec value",
            "body": "complete API body",
        }
    ]
    merged = records_with_codec_extraction(
        records,
        {"extracted": {"title": "HTML title"}},
        payload={},
        url="https://example.com/a",
        script_id=3,
        runtime_enrichment_fields=["body"],
        codec_owned_fields=["title", "summary"],
    )

    assert merged == [
        {
            "source_url": "https://example.com/a",
            "title": "HTML title",
            "body": "complete API body",
        }
    ]


def test_codec_merge_projects_mechanical_extraction_fields_out_of_public_record() -> None:
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.contracts import TemplateContract
    from webarchiver.site_ai.execution_assertions import records_with_codec_extraction

    template = Template(
        parts=["<h1>", Hole(field="title"), "</h1>", Hole(field="region_71")],
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title"]},
            "runtime_asserts": {"body_not_empty": False},
        },
    )
    contract = TemplateContract.from_template(
        prepare_codec_template(template, apex_hostname="example.com")
    )
    merged = records_with_codec_extraction(
        [{
            "source_url": "https://example.com/a",
            "title": "unverified",
            "region_71": "script value",
        }],
        {"extracted": {"title": "HTML title", "region_71": "mechanical"}},
        payload={},
        url="https://example.com/a",
        script_id=3,
        codec_owned_fields=["title"],
        contract=contract,
    )

    assert merged == [{"source_url": "https://example.com/a", "title": "HTML title"}]


def test_codec_merge_rejects_codec_output_for_runtime_owned_field() -> None:
    from webarchiver.site_ai.execution_assertions import records_with_codec_extraction
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    with pytest.raises(SiteAiAssertionError, match="runtime enrichment collides"):
        records_with_codec_extraction(
            [{"source_url": "https://example.com/a", "body": "api"}],
            {"extracted": {"body": "html"}},
            payload={},
            url="https://example.com/a",
            script_id=3,
            runtime_enrichment_fields=["body"],
            codec_owned_fields=[],
        )


def test_derive_codec_meta_defaults_body_assert_from_schema_when_omitted():
    listing = Template(
        parts=["<h1>", Hole(field="title"), "</h1>"],
        meta={"runtime_asserts": {"title_min_chars": 1}},
    )
    detail = Template(
        parts=["<article>", Hole(field="body"), "</article>"],
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "body"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "runtime_asserts": {"render_must_include": ["body"]},
        },
    )

    listing_meta = derive_codec_meta(listing, apex_hostname="shop.example")
    detail_meta = derive_codec_meta(detail, apex_hostname="shop.example")

    assert listing_meta["runtime_asserts"] == {
        "title_min_chars": 1,
        "body_not_empty": False,
    }
    assert detail_meta["runtime_asserts"] == {
        "render_must_include": ["body"],
        "body_not_empty": True,
    }


def test_derive_codec_meta_preserves_explicit_body_assert():
    template = Template(
        parts=["<article>", Hole(field="body"), "</article>"],
        meta={"runtime_asserts": {"body_not_empty": False}},
    )

    assert derive_codec_meta(template, apex_hostname="shop.example")[
        "runtime_asserts"
    ]["body_not_empty"] is False


def test_prepare_codec_template_preserves_owned_attr_prefixes():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.codec import from_codec_html

    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"article","sample_count":1,'
        '"owned_attr_prefixes":["data-wa--assert-depth"]}\n'
        "</script>\n"
        '<main><div data-wa--assert-depth="structure">{{title}}</div></main>'
    )
    template = prepare_codec_template(from_codec_html(codec), apex_hostname="shop.example")
    emitted = to_codec_html(template)

    assert template.meta["owned_attr_prefixes"] == ["data-wa--assert-depth"]
    assert '"owned_attr_prefixes"' in emitted
    assert 'data-wa--assert-depth="structure"' in emitted


def test_derive_codec_meta_uses_hole_derive_as_fn_authority():
    t = Template(
        parts=[
            "<h1>", Hole(field="title"), '</h1><a href="/p/',
            Hole(field="slug", derive=["slugify", {"field": "title"}]),
            '">Reviews</a>',
        ],
        meta={"derives": {"slug": {"fn": ["slugify", {"field": "stale"}], "match": "normalized", "on_fail": "warn"}}},
    )

    meta = derive_codec_meta(t, apex_hostname="shop.example")

    assert meta["derives"]["slug"] == {
        "fn": ["slugify", {"field": "title"}],
        "match": "normalized",
        "on_fail": "warn",
    }


def test_derive_codec_meta_preserves_authored_record_schema():
    t = Template(
        parts=["<h1>", Hole(field="title"), "</h1><span>", Hole(field="sku"), "</span>"],
        meta={
            "record_schema": {
                "record_type": "product",
                "required_fields": ["source_url", "title", "sku"],
                "optional_fields": [],
                "key_fields": ["sku"],
            },
            "semantic_policy": {"useful_data": ["title", "sku"]},
        },
    )

    meta = derive_codec_meta(t, apex_hostname="shop.example")

    assert meta["record_schema"] == {
        "record_type": "product",
        "required_fields": ["source_url", "title", "sku"],
        "optional_fields": [],
        "key_fields": ["sku"],
    }


def test_derive_codec_meta_ignores_incomplete_legacy_record_schema():
    t = Template(parts=["<h1>", Hole(field="title"), "</h1>"], meta={"record_schema": {"title": "text"}})

    meta = derive_codec_meta(t, apex_hostname="shop.example")

    assert meta["record_schema"]["record_type"] == "type-0"
    assert meta["record_schema"]["key_fields"] == ["source_url"]


def test_derive_codec_meta_matches_transparent_scope_record_shape():
    inner = Template(parts=["<h1>", Hole(field="title"), "</h1>"])
    t = Template(parts=["<main>", Hole(field="scope", kind="scope", body=inner), "</main>"])

    meta = derive_codec_meta(t, apex_hostname="shop.example")

    assert meta["record_schema"]["required_fields"] == ["source_url", "title"]
    assert meta["record_schema"]["optional_fields"] == []
    assert meta["semantic_policy"]["useful_data"] == ["title"]


def test_derive_codec_meta_ignores_masked_scope_record_shape():
    inner = Template(parts=['<div class="ad">', Hole(field="ad_text"), "</div>"])
    t = Template(parts=[
        "<main><h1>", Hole(field="title"), "</h1>",
        Hole(field="scope", kind="scope", body=inner, assert_depth="structure"),
        "</main>",
    ])

    meta = derive_codec_meta(t, apex_hostname="shop.example")

    assert meta["record_schema"]["required_fields"] == ["source_url", "title"]
    assert meta["record_schema"]["optional_fields"] == []
    assert meta["semantic_policy"]["useful_data"] == ["title"]


def test_derive_codec_meta_keeps_iterator_item_fields_nested():
    item = Template(parts=["<li>", Hole(field="name"), "</li>"])
    t = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item), "</ul>"])

    meta = derive_codec_meta(t, apex_hostname="shop.example")

    assert meta["record_schema"]["required_fields"] == ["source_url"]
    assert meta["record_schema"]["optional_fields"] == ["items"]
    assert meta["semantic_policy"]["useful_data"] == ["items"]


def test_nested_iterator_derive_validates_against_item_record_scope():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree import assert_extract

    item = Template(parts=[
        "<li><span>",
        Hole(field="name"),
        '</span><a href="/p/',
        Hole(field="slug", derive=["slugify", {"field": "name"}]),
        '">open</a></li>',
    ])
    t = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item), "</ul>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    prepare_codec_template(t, apex_hostname="shop.example")
    result = assert_extract(t, '<ul><li><span>Hello World</span><a href="/p/hello-world">open</a></li></ul>')

    assert result.status == "ok"
    assert result.extracted == {"items": [{"name": "Hello World"}]}


def test_nested_iterator_derive_rejects_unknown_item_scope_field():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    item = Template(parts=[
        "<li><span>",
        Hole(field="name"),
        '</span><a href="/p/',
        Hole(field="slug", derive=["slugify", {"field": "missing"}]),
        '">open</a></li>',
    ])
    t = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item), "</ul>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    with pytest.raises(SitePackageError, match="derive for slug references fields"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_masked_scope_derive_metadata_is_not_executable_contract():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=[
        "<div>",
        Hole(field="name"),
        '<a href="/p/',
        Hole(field="slug", derive=["eval", {"field": "missing"}]),
        '">open</a></div>',
    ])
    t = Template(parts=["<main>", Hole(field="scope", kind="scope", body=inner, assert_depth="structure"), "</main>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert "derives" not in t.meta
    assert plan.derives_by_hole == {}


def test_extract_false_scope_derive_metadata_remains_executable_contract():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    inner = Template(parts=[
        "<div>",
        Hole(field="name"),
        '<a href="/p/',
        Hole(field="slug", derive=["slugify", {"field": "missing"}]),
        '">open</a></div>',
    ])
    t = Template(parts=["<main>", Hole(field="scope", kind="scope", body=inner, extract=False), "</main>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    with pytest.raises(SitePackageError, match="derive for slug references fields"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_masked_scope_volatile_metadata_is_not_executable_contract():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=["<div>", Hole(field="csrf", volatile=True), "</div>"])
    t = Template(parts=["<main>", Hole(field="scope", kind="scope", body=inner, assert_depth="structure"), "</main>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert "volatiles" not in t.meta
    assert plan.volatiles == {}


def test_masked_scope_authored_volatile_metadata_is_dropped():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=["<div>", Hole(field="csrf", volatile=True), "</div>"])
    t = Template(
        parts=["<main>", Hole(field="scope", kind="scope", body=inner, assert_depth="structure"), "</main>"],
        meta={"volatiles": {"csrf": {"type": "string", "min_len": 99}}},
    )

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert "volatiles" not in t.meta
    assert plan.volatiles == {}


def test_extract_false_scope_volatile_metadata_remains_executable_contract():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=["<div>", Hole(field="csrf", volatile=True), "</div>"])
    t = Template(parts=["<main>", Hole(field="scope", kind="scope", body=inner, extract=False), "</main>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert t.meta["volatiles"] == {"csrf": {"type": "string"}}
    assert "csrf" in plan.volatiles


def test_authored_volatile_metadata_without_hole_fails_closed():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    t = Template(parts=["<main>", Hole(field="title"), "</main>"], meta={"volatiles": {"ghost": {"type": "string"}}})

    with pytest.raises(SitePackageError, match="volatiles reference fields"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_codec_governance_rejects_iterator_without_leading_anchor():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    t = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=Template(parts=[Hole(field="item"), "</li>"])),
        "</ul>",
    ])

    with pytest.raises(SitePackageError, match="iterator_unanchored"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_masked_scope_embedded_align_is_not_executable_contract():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="json",
            embedded_align={"data_paths": ["id"], "path_fields": {"missing": "item_id"}},
        ),
        "</script>",
    ])
    t = Template(parts=["<main>", Hole(field="scope", kind="scope", body=inner, assert_depth="structure"), "</main>"])
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert plan.json_carriers == {}


def test_masked_scope_authored_json_volatile_metadata_is_dropped():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="json",
            embedded_align={"volatile_paths": {"buildId": "build_id"}},
        ),
        "</script>",
    ])
    t = Template(
        parts=["<main>", Hole(field="scope", kind="scope", body=inner, assert_depth="structure"), "</main>"],
        meta={"volatiles": {"build_id": {"type": "string", "min_len": 8}}},
    )

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert "volatiles" not in t.meta
    assert plan.volatiles == {}
    assert plan.json_carriers == {}


def test_masked_scope_authored_derive_metadata_is_dropped():
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    inner = Template(parts=[
        "<div>",
        Hole(field="name"),
        '<a href="/p/',
        Hole(field="slug", derive=["slugify", {"field": "missing"}]),
        '">open</a></div>',
    ])
    t = Template(
        parts=["<main>", Hole(field="scope", kind="scope", body=inner, assert_depth="structure"), "</main>"],
        meta={"derives": {"slug": {"fn": ["slugify", {"field": "missing"}], "match": "exact"}}},
    )

    prepare_codec_template(t, apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(t))

    assert "derives" not in t.meta
    assert plan.derives_by_hole == {}


def test_authored_derive_metadata_without_hole_fails_closed():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    t = Template(
        parts=["<main>", Hole(field="title"), "</main>"],
        meta={"derives": {"ghost": {"fn": ["slugify", {"field": "title"}], "match": "exact"}}},
    )

    with pytest.raises(SitePackageError, match="derive target is not a derived codec hole"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_codec_governance_rejects_derived_fields_in_record_schema():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    t = Template(
        parts=["<h1>", Hole(field="title"), '</h1><a href="/p/', Hole(field="slug", derive=["slugify", {"field": "title"}]), '">open</a>'],
        meta={
            "record_schema": {"record_type": "product", "required_fields": ["source_url", "slug"], "key_fields": ["source_url"]},
            "semantic_policy": {"useful_data": ["title"]},
        },
    )

    with pytest.raises(SitePackageError, match="record_schema references unknown codec fields"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_codec_governance_rejects_derived_fields_in_record_asserts():
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    t = Template(
        parts=["<h1>", Hole(field="title"), '</h1><a href="/p/', Hole(field="slug", derive=["slugify", {"field": "title"}]), '">open</a>'],
        meta={"record_asserts": [{"assert": "equal", "fields": ["title", "slug"], "tol": "exact"}]},
    )

    with pytest.raises(SitePackageError, match="record_asserts reference unknown fields"):
        prepare_codec_template(t, apex_hostname="shop.example")


def test_codec_structural_assert_replaces_selector_asserts(tmp_path):
    import pytest

    from webarchiver.site_ai.execution_assertions import assert_codec_structure
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    pkg = _codec_package(tmp_path)
    package = SimpleNamespace(package_path=str(pkg))
    assert_codec_structure(package, _shop(5), url="https://shop.example/p/5", script_path=str(pkg / "0.py"))   # clean page: no raise
    with pytest.raises(SiteAiAssertionError):                                        # foreign page: structure fail
        assert_codec_structure(
            package,
            "<html><body><form><input type='password'></form></body></html>",
            url="x",
            script_path=str(pkg / "0.py"),
        )


def test_migrate_legacy_package_to_codec(tmp_path):
    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.package_lineage import load_package_manifest
    from webarchiver.site_ai.package_migration import migrate_package_to_codec

    # A legacy package has no per-crawler codec yet; migration re-induces from
    # historical captures instead of mechanically translating template.json.
    pkg = tmp_path / "legacy"
    pkg.mkdir()
    (pkg / "0.py").write_text("# legacy routed crawler\n", encoding="utf-8")

    out = migrate_package_to_codec(pkg, captures_by_script={"0.py": [{"html": _shop(i)} for i in range(6)]})
    assert out["extraction_engine"] == "codec"
    migrated = load_codec(pkg, script_path=pkg / "0.py")
    assert migrated.meta["extraction_engine"] == "codec"          # now flips to codec extraction
    assert (pkg / "0.codec.html").exists()                        # same-number codec artifact written
    assert not (pkg / "contracts" / "codec.html").exists()
    assert "source_url" in migrated.meta["record_schema"]["required_fields"]
    manifest = load_package_manifest(pkg)
    assert out["crawler_count"] == 1
    assert [(row.script_id, row.script, row.codec) for row in manifest.crawlers] == [(0, "0.py", "0.codec.html")]


def test_migrate_shared_chrome_multi_form_codec_returns_form_schema(tmp_path, monkeypatch):
    import importlib

    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.package_migration import migrate_package_to_codec

    template = Template(
        parts=[
            "<header><b>", Hole(field="site"), "</b></header><main>",
            Hole(field="page", kind="oneof", arms=[
                ("article", Template(parts=["<article><h1>", Hole(field="title"), "</h1></article>"])),
                ("table", Template(parts=["<table><td>", Hole(field="cell"), "</td></table>"])),
            ]),
            "</main><footer>", Hole(field="locale"), "</footer>",
        ],
        sample_count=4,
    )
    induce_module = importlib.import_module("webarchiver.site_ai.template_tree.induce")
    monkeypatch.setattr(induce_module, "induce", lambda _samples: [template])

    pages = [
        {"html": "<header><b>Docs</b></header><main><article><h1>Guide</h1></article></main><footer>en</footer>"},
        {"html": "<header><b>Shop</b></header><main><table><td>Bolt</td></table></main><footer>de</footer>"},
    ] * 2
    pkg = tmp_path / "legacy-multi-form"
    pkg.mkdir()
    (pkg / "0.py").write_text("# multi-form crawler\n", encoding="utf-8")

    out = migrate_package_to_codec(pkg, captures_by_script={"0.py": pages})

    assert out["record_forms"] == ["article", "table"]
    assert set(out["record_schema"]["oneof_forms"]) == {"article", "table"}
    assert "record_type" not in out
    migrated = load_codec(pkg, script_path=pkg / "0.py")
    forms = migrated.meta["record_schema"]["oneof_forms"]
    assert forms["article"]["required_fields"] == ["source_url", "site", "title", "locale"]
    assert forms["table"]["required_fields"] == ["source_url", "site", "cell", "locale"]


def test_migrate_package_requires_per_crawler_history(tmp_path):
    import json

    import pytest

    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.package_migration import migrate_package_to_codec

    pkg = tmp_path / "legacy"
    pkg.mkdir()
    (pkg / "0.py").write_text("# product crawler\n", encoding="utf-8")
    (pkg / "contracts").mkdir()
    (pkg / "contracts" / "template.json").write_text(json.dumps({"retired": "ignored"}), encoding="utf-8")

    with pytest.raises(SitePackageError, match="requires per-crawler historical captures"):
        migrate_package_to_codec(pkg)


def test_migrate_multi_crawler_package_reinduces_each_crawler_from_history(tmp_path):
    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.package_lineage import load_package_manifest
    from webarchiver.site_ai.package_migration import migrate_package_to_codec
    from webarchiver.site_ai.template_tree import assert_extract

    def product(i: int) -> str:
        return f"<main><h1>Product {i}</h1><p>${10 + i}.00</p></main>"

    def article(i: int) -> str:
        return f"<article><h1>Article {i}</h1><time>2026-06-{10 + i}</time></article>"

    pkg = tmp_path / "legacy-routed"
    pkg.mkdir()
    (pkg / "0.py").write_text("# product crawler\n", encoding="utf-8")
    (pkg / "1.py").write_text("# article crawler\n", encoding="utf-8")

    out = migrate_package_to_codec(
        pkg,
        captures_by_script={
            "0.py": [{"html": product(i), "url": f"https://x.test/p/{i}"} for i in range(3)],
            "1.py": [{"html": article(i), "url": f"https://x.test/a/{i}"} for i in range(3)],
        },
    )

    assert len(out["codec_paths"]) == 2
    assert out["crawler_count"] == 2
    manifest = load_package_manifest(pkg)
    assert [(row.script_id, row.script, row.codec) for row in manifest.crawlers] == [
        (0, "0.py", "0.codec.html"),
        (1, "1.py", "1.codec.html"),
    ]
    assert (pkg / "0.codec.html").read_text(encoding="utf-8") != (pkg / "1.codec.html").read_text(encoding="utf-8")
    assert assert_extract(load_codec(pkg, script_path=pkg / "0.py"), product(9)).status == "ok"
    assert assert_extract(load_codec(pkg, script_path=pkg / "1.py"), article(9)).status == "ok"


def test_migrate_legacy_package_preserves_manifest_script_id(tmp_path):
    from webarchiver.site_ai.package_lineage import load_package_manifest
    from webarchiver.site_ai.package_migration import migrate_package_to_codec

    pkg = tmp_path / "42"
    pkg.mkdir()
    (pkg / "0.py").write_text("# legacy primary crawler\n", encoding="utf-8")
    (pkg / "manifest.json").write_text(
        json.dumps({
            "apex_hostname": "shop.example",
            "apex_domain_id": 42,
            "script_id": 99,
            "status": "approved",
            "entrypoints": {"router": "router.py"},
        }),
        encoding="utf-8",
    )
    (pkg / "contracts").mkdir()
    (pkg / "contracts" / "template.json").write_text("{}", encoding="utf-8")

    migrate_package_to_codec(pkg, captures_by_script={"0.py": [{"html": _shop(i)} for i in range(6)]})

    manifest = load_package_manifest(pkg)
    assert manifest.script_id == 99
    assert [(row.script_id, row.script, row.codec) for row in manifest.crawlers] == [(99, "0.py", "0.codec.html")]
    assert not (pkg / "contracts" / "template.json").exists()


def test_load_codec_uses_content_hash_plan_cache(tmp_path):
    from webarchiver.site_ai.codec_loader import clear_codec_source_cache, load_codec
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache, plan_cache_info

    clear_codec_source_cache()
    clear_plan_cache()
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")
    payload = to_codec_html(t)

    pkg_a = tmp_path / "a"
    pkg_b = tmp_path / "b"
    for pkg in (pkg_a, pkg_b):
        pkg.mkdir()
        (pkg / "0.py").write_text("# crawler\n", encoding="utf-8")
        (pkg / "0.codec.html").write_text(payload, encoding="utf-8")

    plan_a = load_codec(pkg_a, script_path=pkg_a / "0.py")
    plan_b = load_codec(pkg_b, script_path=pkg_b / "0.py")
    assert plan_a is plan_b
    assert plan_a.digest == plan_b.digest
    assert plan_cache_info()["size"] == 1

    changed = payload.replace("shop.example", "other.example")
    (pkg_b / "0.codec.html").write_text(changed, encoding="utf-8")
    plan_c = load_codec(pkg_b, script_path=pkg_b / "0.py")
    assert plan_c is not plan_a
    assert plan_c.digest != plan_a.digest
    assert plan_cache_info()["size"] == 2


def test_plan_digest_accepts_surrogateescape_text():
    from webarchiver.site_ai.template_tree.plan import plan_digest

    assert plan_digest("codec.html", "\udcff") == plan_digest("codec.html", b"\xff".decode("utf-8", errors="surrogateescape"))


def test_routed_codec_large_json_hot_path_profile(tmp_path, monkeypatch):
    import webarchiver.site_ai.template_tree.plan as plan_mod
    import webarchiver.site_ai.template_tree.residual as residual_mod
    from webarchiver.site_ai.codec_loader import clear_codec_source_cache, load_codec
    from webarchiver.site_ai.template_tree import assert_extract, render
    from webarchiver.site_ai.template_tree import embedded
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache, plan_cache_info
    from webarchiver.site_ai.template_tree.residual import apply_residual

    clear_codec_source_cache()
    clear_plan_cache()
    template = Template(parts=[
        "<main><h1>",
        Hole(field="title"),
        '</h1><script type="application/json">',
        Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": [],
            },
        ),
        "</script></main>",
    ])
    pkg = tmp_path / "7"
    pkg.mkdir()
    (pkg / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    (pkg / "0.codec.html").write_text(to_codec_html(template), encoding="utf-8")

    plan = load_codec(pkg, script_path=pkg / "0.py")

    def fail_recompile(*_args, **_kwargs):
        raise AssertionError("routed codec Plan must be reused by content hash")

    monkeypatch.setattr(plan_mod, "from_codec_html", fail_recompile)
    assert load_codec(pkg, script_path=pkg / "0.py") is plan
    assert plan_cache_info()["size"] == 1

    blob = "SKIPPED_BLOB:" + ("x" * (1024 * 1024 + 31))
    body = (
        '{"huge":[{"skip":' + json.dumps(blob) + ',"nested":{"deep":"SKIPPED_DEEP"}},'
        '{"skip":"SKIPPED_VALUE_2"}],'
        '"props":{"kind":"product","items":[{"price":10},{"price":42.50}]}}'
    )
    page = f'<main><h1>Boot</h1><script type="application/json">{body}</script></main>'
    assert len(page) > 1_000_000

    def fail_full_parse(*_args, **_kwargs):
        raise AssertionError("aligned routed large JSON must use projection, not full parse")

    def fail_render_diff(*_args, **_kwargs):
        raise AssertionError("routed assert_extract must emit residual in-pass, not via render+diff")

    decoder = json.JSONDecoder(parse_int=str, parse_float=str)
    raw_decode_calls: list[tuple[str, int]] = []

    class DecoderSpy:
        def raw_decode(self, text: str, idx: int = 0):
            raw_decode_calls.append((text[idx:idx + 24], idx))
            return decoder.raw_decode(text, idx)

    original_scanstring = embedded.scanstring
    decoded_strings: list[str] = []

    def scanstring_spy(source: str, end: int, *args, **kwargs):
        value, pos = original_scanstring(source, end, *args, **kwargs)
        decoded_strings.append(value)
        return value, pos

    monkeypatch.setattr(embedded, "parse_named", fail_full_parse)
    monkeypatch.setattr(residual_mod, "_diff", fail_render_diff)
    monkeypatch.setattr(embedded, "_PROJECT_DECODER", DecoderSpy())
    monkeypatch.setattr(embedded, "scanstring", scanstring_spy)

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {"title": "Boot", "carrier.props.items[1].price": "42.50"}
    assert apply_residual(render(plan, result.extracted), result.residual) == page
    assert len(raw_decode_calls) == 2
    assert raw_decode_calls[0][0].startswith('"product"') and raw_decode_calls[0][1] == body.index('"product"')
    assert raw_decode_calls[1][0].startswith("42.50") and raw_decode_calls[1][1] == body.index("42.50")
    assert "huge" in decoded_strings and "props" in decoded_strings and "price" in decoded_strings
    assert "skip" not in decoded_strings
    assert "nested" not in decoded_strings
    assert "deep" not in decoded_strings
    assert max(map(len, decoded_strings)) < 32


def test_codec_hot_path_profile_reports_wall_clock_and_round_trip(tmp_path):
    from webarchiver.site_ai.template_tree.hot_path_profile import codec_hot_path_profile

    pkg = _codec_package(tmp_path)
    page = _shop(8)

    profile = codec_hot_path_profile(
        package_dir=pkg,
        script_path=pkg / "0.py",
        html=page,
        iterations=2,
        warmup=1,
        verify_round_trip=True,
    )

    assert profile["profile"] == "site-ai-codec-hot-path-profile-v1"
    assert profile["codec_digest"]
    assert profile["page_bytes"] == len(page.encode("utf-8"))
    assert profile["iterations"] == 2
    assert profile["warmup_iterations"] == 1
    assert profile["status_counts"] == {"ok": 2}
    assert profile["last_status"] == "ok"
    assert profile["last_extracted_field_count"] >= 2
    assert profile["round_trip_ok"] is True
    assert profile["load_seconds"] >= 0
    assert profile["extract_mean_seconds"] >= 0
    assert profile["extract_pages_per_second"] is not None
    assert profile["tracemalloc_peak_bytes"] > 0


def test_load_codec_uses_bounded_source_cache(tmp_path, monkeypatch):
    from webarchiver.site_ai.codec_loader import clear_codec_source_cache, codec_source_cache_info, load_codec
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache

    clear_codec_source_cache()
    clear_plan_cache()
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")
    payload = to_codec_html(t)
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    codec = pkg / "0.codec.html"
    (pkg / "0.py").write_text("# crawler\n", encoding="utf-8")
    codec.write_text(payload, encoding="utf-8")

    reads = {"count": 0}
    original_read_text = Path.read_text

    def count_codec_reads(self, *args, **kwargs):
        if Path(self) == codec:
            reads["count"] += 1
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", count_codec_reads)

    first = load_codec(pkg, script_path=pkg / "0.py")
    second = load_codec(pkg, script_path=pkg / "0.py")

    assert second is first
    assert reads["count"] == 1
    assert codec_source_cache_info()["size"] == 1

    codec.write_text(payload.replace("shop.example", "other.example"), encoding="utf-8")
    changed = load_codec(pkg, script_path=pkg / "0.py")

    assert changed is not first
    assert changed.digest != first.digest
    assert reads["count"] == 2
    info = codec_source_cache_info()
    assert info["size"] == 1
    assert info["paths"] == [str(codec.resolve(strict=False))]


def test_codec_source_cache_honors_configured_capacity(tmp_path, monkeypatch):
    from webarchiver.site_ai.codec_loader import clear_codec_source_cache, codec_source_cache_info, load_codec
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache

    monkeypatch.setenv("WEBARCHIVER_CODEC_SOURCE_CACHE_SIZE", "1")
    clear_codec_source_cache()
    clear_plan_cache()
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")
    payload = to_codec_html(t)
    packages = []
    for name in ("a", "b"):
        pkg = tmp_path / name
        pkg.mkdir()
        (pkg / "0.py").write_text("# crawler\n", encoding="utf-8")
        (pkg / "0.codec.html").write_text(payload.replace("shop.example", f"{name}.example"), encoding="utf-8")
        packages.append(pkg)

    load_codec(packages[0], script_path=packages[0] / "0.py")
    load_codec(packages[1], script_path=packages[1] / "0.py")

    info = codec_source_cache_info()
    assert info["capacity"] == 1
    assert info["size"] == 1
    assert info["paths"] == [str((packages[1] / "0.codec.html").resolve(strict=False))]


def test_load_codec_rejects_script_paths_outside_package(tmp_path):
    from webarchiver.site_ai.errors import SitePackageError
    from webarchiver.site_ai.codec_loader import load_codec

    pkg = tmp_path / "pkg"
    outside = tmp_path / "outside"
    pkg.mkdir()
    outside.mkdir()
    (pkg / "0.py").write_text("# crawler\n", encoding="utf-8")
    (pkg / "0.codec.html").write_text(to_codec_html(Template(parts=["<h1>", Hole(field="title"), "</h1>"])), encoding="utf-8")
    (outside / "0.py").write_text("# outside\n", encoding="utf-8")
    (outside / "0.codec.html").write_text(to_codec_html(Template(parts=["<p>", Hole(field="body"), "</p>"])), encoding="utf-8")

    with pytest.raises(SitePackageError, match="escapes package root"):
        load_codec(pkg, script_path=outside / "0.py")
    with pytest.raises(SitePackageError, match="escapes package root"):
        load_codec(pkg, script_path="../outside/0.py")


def test_plan_precompiles_json_volatile_path_shapes():
    from webarchiver.site_ai.template_tree import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    t = Template(
        parts=[
            "<script>",
            Hole(
                field="data",
                content_kind="rich_html",
                embedded="ld+json",
                embedded_align={
                    "constant": {"type": "product"},
                    "data_paths": [],
                    "volatile_paths": {"build": "build_id"},
                },
            ),
            "</script>",
        ],
        meta={"volatiles": {"build_id": {"type": "string", "charset": "hex", "min_len": 4}}},
    )
    plan = compile_codec_html(to_codec_html(t))

    volatile_plan = plan.volatile_for("build_id")
    assert volatile_plan is not None
    assert volatile_plan.shape_error("a1B2") is None
    assert volatile_plan.shape_error("not-hex") == "volatile_shape_mismatch"
    assert assert_extract(plan, '<script>{"type":"product","build":"a1B2"}</script>').status == "ok"
    assert assert_extract(plan, '<script>{"type":"product","build":"not-hex"}</script>').status == "drift"


def test_compile_codec_html_rejects_unanchored_templates():
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    cases = [
        (Template(parts=[Hole(field="title")]), "at least one literal anchor"),
        (
            Template(parts=["<ul>", Hole(field="items", kind="iter", item=Template(parts=[Hole(field="item"), "</li>"])), "</ul>"]),
            "iterator_unanchored",
        ),
        (
            Template(parts=["<main>", Hole(field="promo", kind="opt", body=Template(parts=[Hole(field="text"), "</aside>"])), "</main>"]),
            "optional_unanchored",
        ),
    ]
    for template, message in cases:
        with pytest.raises(ValueError, match=message):
            compile_codec_html(to_codec_html(template))


def test_compile_codec_html_rejects_invalid_record_asserts():
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    cases = [
        (
            Template(parts=["<h1>", Hole(field="title"), "</h1>"], meta={"record_asserts": [{"assert": "equal", "fields": ["title"]}]}),
            "at least two fields",
        ),
        (
            Template(parts=["<h1>", Hole(field="title"), "</h1>"], meta={"record_asserts": [{"assert": "equal", "fields": ["title", "missing"]}]}),
            "unknown fields",
        ),
        (
            Template(parts=["<h1>", Hole(field="title"), "</h1><p>", Hole(field="body"), "</p>"], meta={"record_asserts": [{"assert": "equal", "fields": ["title", "body"], "tol": "numeric±many"}]}),
            "tol is invalid",
        ),
    ]
    for template, message in cases:
        with pytest.raises(ValueError, match=message):
            compile_codec_html(to_codec_html(template))


def test_compile_codec_html_builds_hot_path_subplans():
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    t = Template(parts=[
        "<main><h1>",
        Hole(field="title"),
        '</h1><a href="/p/',
        Hole(field="slug", derive=["slugify", {"field": "title"}]),
        '">Reviews</a>',
        Hole(
            field="scope",
            kind="scope",
            assert_depth="structure",
            body=Template(parts=['<div class="ad"><span>', Hole(field="ad_text"), "</span></div>"]),
        ),
        '<script id="__NEXT_DATA__" type="application/json">',
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="__NEXT_DATA__",
            embedded_align={"constant": {"kind": "product"}, "data_paths": ["id", "title"], "decode": []},
        ),
        '</script><input name="csrf" value="',
        Hole(field="csrf", volatile=True),
        '"></main>',
    ], meta={
        "derives": {"slug": {"fn": ["slugify", {"field": "title"}], "match": "exact", "on_fail": "hard_fail"}},
        "volatiles": {"csrf": {"type": "string", "charset": "hex", "min_len": 4, "max_len": 8}},
        "record_asserts": [{"assert": "equal", "fields": ["title", "data.title"], "tol": "normalized"}],
    })

    plan = compile_codec_html(to_codec_html(t))
    scope = next(h for h in plan.walk_holes() if h.kind == "scope")
    carrier = next(h for h in plan.walk_holes() if h.embedded)

    assert any(anchor.canonical for anchor in plan.anchors.values())
    assert plan.structure_skeleton_for(scope) == (
        ("open", "div", ("ad",)),
        ("open", "span", ()),
        ("close", "span"),
        ("close", "div"),
    )
    carrier_plan = plan.json_carrier_for(carrier)
    assert carrier_plan is not None
    assert carrier_plan.data_paths == ("id", "title")
    assert carrier_plan.constant_paths == ("kind",)
    assert carrier_plan.constant_values == (("kind", "product"),)
    volatile_plan = plan.volatile_for("csrf")
    assert volatile_plan is not None
    assert volatile_plan.pattern is not None
    assert volatile_plan.shape_error("a1B2") is None
    assert volatile_plan.shape_error("not-hex") == "volatile_shape_mismatch"
    derive_plan = plan.derive_for("slug")
    assert derive_plan is not None
    assert derive_plan.evaluate({"title": "Hello World"}) == "hello-world"
    assert len(plan.record_asserts) == 1
    assert plan.record_asserts[0].fields == ("title", "data.title")
    assert plan.record_asserts[0].tol == "normalized"
    from webarchiver.site_ai.template_tree import assert_extract

    good = (
        '<main><h1>Hello World</h1><a href="/p/hello-world">Reviews</a><div class="ad"><span>ad copy</span></div>'
        '<script id="__NEXT_DATA__" type="application/json">{"kind":"product","id":42,"title":"hello   world"}</script>'
        '<input name="csrf" value="a1B2"></main>'
    )
    bad = good.replace("a1B2", "not-hex")
    bad_derive = good.replace("hello-world", "wrong", 1)
    bad_relation = good.replace('"hello   world"', '"different"')
    assert assert_extract(plan, good).status == "ok"
    assert assert_extract(plan, bad).status == "drift"
    assert assert_extract(plan, bad_derive).status == "drift"
    assert assert_extract(plan, bad_relation).status == "drift"


def test_plan_uses_hole_scoped_derive_rules_for_duplicate_field_names():
    from webarchiver.site_ai.template_tree import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_codec_html
    from webarchiver.site_ai.template_tree.render import render

    item = Template(parts=[
        "<li><span>",
        Hole(field="name"),
        '</span><a href="/i/',
        Hole(field="slug", derive=["slugify", {"field": "name"}]),
        '">item</a></li>',
    ])
    t = Template(parts=[
        "<h1>",
        Hole(field="title"),
        '</h1><a href="/r/',
        Hole(field="slug", derive=["slugify", {"field": "title"}]),
        '">root</a><ul>',
        Hole(field="items", kind="iter", item=item),
        "</ul>",
    ], meta={"derives": {"slug": {"fn": ["slugify", {"field": "name"}], "match": "exact", "on_fail": "hard_fail"}}})
    plan = compile_codec_html(to_codec_html(t))
    page = (
        '<h1>Root Title</h1><a href="/r/root-title">root</a><ul>'
        '<li><span>Item Name</span><a href="/i/item-name">item</a></li></ul>'
    )

    result = assert_extract(plan, page)
    rendered = render(plan, {"title": "Root Title", "items": [{"name": "Item Name"}]})

    assert result.status == "ok"
    assert result.extracted == {"title": "Root Title", "items": [{"name": "Item Name"}]}
    assert rendered == page
    assert len(plan.derives_by_hole) == 2


def test_anchor_prefix_plan_verifies_full_literal_before_accepting_match():
    from webarchiver.site_ai.template_tree import assert_extract
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    literal = "A" * 80 + "<h1>"
    t = Template(parts=[literal, Hole(field="title"), "</h1>"])
    plan = compile_codec_html(to_codec_html(t))
    first_anchor = next(iter(plan.anchors.values()))
    page = "A" * 64 + "WRONG" + literal + "Hi</h1>"

    assert first_anchor.unique_in_template is True
    assert len(first_anchor.prefix) == 64
    result = assert_extract(plan, page)
    assert result.status == "ok"
    assert result.extracted["title"] == "Hi"


def test_anchor_prefix_uniqueness_is_budgeted_per_scope(monkeypatch):
    from webarchiver.site_ai.template_tree import assert_extract
    from webarchiver.site_ai.template_tree.canon import Canon, canon_literal
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    item_literal = "A" * 80 + "<li>"
    tail_literal = "A" * 80 + "<h1>"
    item = Template(parts=[item_literal, Hole(field="label"), "</li>"])
    t = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=item, count=(1, 1, 3)),
        tail_literal,
        Hole(field="tail"),
        "</h1></ul>",
    ])
    plan = compile_codec_html(to_codec_html(t))
    item_anchor = next(anchor for anchor in plan.anchors.values() if anchor.canonical == canon_literal(item_literal))
    tail_anchor = next(anchor for anchor in plan.anchors.values() if anchor.canonical == canon_literal(tail_literal))

    assert item_anchor.unique_in_template is False
    assert tail_anchor.unique_in_template is False
    assert item_anchor.unique_in_scope is True
    assert tail_anchor.unique_in_scope is True

    needles: list[str] = []
    original_find = Canon.find

    def record_find(self, anchor: str, start: int = 0, end: int | None = None):
        needles.append(anchor)
        return original_find(self, anchor, start, end)

    monkeypatch.setattr(Canon, "find", record_find)
    page = "<ul>" + item_literal + "One</li>" + tail_literal + "Done</h1></ul>"

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {"items": [{"label": "One"}], "tail": "Done"}
    assert item_anchor.prefix in needles
    assert tail_anchor.prefix in needles


def test_plan_cache_honors_configured_capacity(monkeypatch):
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache, compile_codec_html, plan_cache_info

    monkeypatch.setenv("WEBARCHIVER_CODEC_PLAN_CACHE_SIZE", "1")
    clear_plan_cache()
    t1 = induce([{"html": _shop(i)} for i in range(6)])[0]
    t1.meta = derive_codec_meta(t1, apex_hostname="shop.example")
    t2 = induce([{"html": _shop(i).replace("product", "item")} for i in range(6)])[0]
    t2.meta = derive_codec_meta(t2, apex_hostname="shop.example")

    first = compile_codec_html(to_codec_html(t1))
    second = compile_codec_html(to_codec_html(t2))
    info = plan_cache_info()
    assert info["size"] == 1
    assert info["digests"] == [second.digest]
    assert first.digest != second.digest


def test_drift_evidence_full_fidelity_inline_and_sidecar(tmp_path):
    from webarchiver.site_ai.execution_assertions import drift_evidence

    seven = [{"hole": f"h{i}", "kind": "anchor", "reason": "anchor_missing"} for i in range(7)]
    evidence = drift_evidence(seven, package_path=str(tmp_path))
    assert evidence["drift"] == seven                       # every item, full structure, inline
    assert evidence["drift_total"] == 7
    assert "drift_ref" not in evidence

    many = [{"hole": f"h{i}", "kind": "anchor", "reason": "anchor_missing"} for i in range(230)]
    evidence = drift_evidence(many, package_path=str(tmp_path))
    assert evidence["drift"] == many[:50]                   # fuse decides *where*, not *whether*
    assert evidence["drift_total"] == 230
    sidecar = json.loads(next((tmp_path / "reviews").glob("failure-*.json")).read_text(encoding="utf-8"))
    assert evidence["drift_ref"].endswith(".json")
    assert sidecar["drift"] == many                         # the full list stays reference-reachable


def test_assert_codec_result_evidence_carries_capture_ref_and_full_drift(tmp_path):
    from webarchiver.site_ai.execution_assertions import assert_codec_result
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    payload = {
        "status": "drift",
        "drift": [{"hole": f"h{i}", "kind": "anchor", "reason": "anchor_missing"} for i in range(7)],
    }
    package = SimpleNamespace(id=11, package_path=str(tmp_path))
    capture = {"capture_kind": "get", "capture_id": 5, "artifact_id": 9}
    with pytest.raises(SiteAiAssertionError) as exc:
        assert_codec_result(payload, url="https://shop.example/p/1", package=package, capture=capture)
    evidence = exc.value.evidence
    assert evidence["drift"] == payload["drift"]
    assert evidence["drift_total"] == 7
    assert evidence["capture"] == capture                   # raw page bytes stay reachable by reference


def test_compact_failure_evidence_preserves_drift_structure():
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
    from webarchiver.site_ai.trial_governance import compact_failure_evidence

    drift = [{"hole": f"h{i}", "kind": "anchor", "reason": "anchor_missing", "expected": "x" * 400} for i in range(12)]
    failure = SiteAiAssertionError(
        "codec structural assert failed: drift",
        failure_kind="structure_assert_fail",
        evidence={
            "url": "https://shop.example/p/1",
            "drift": drift,
            "drift_total": 12,
            "capture": {"capture_kind": "get", "capture_id": 5, "artifact_id": 9},
            "note": "y" * 400,
        },
    )
    payload = compact_failure_evidence(failure, rewrite_failures=1)
    evidence = payload["evidence"]
    assert evidence["drift"] == drift                       # no list cap, no str() flattening
    assert evidence["capture"] == {"capture_kind": "get", "capture_id": 5, "artifact_id": 9}
    assert evidence["note"] == "y" * 300                    # non-whitelisted keys keep the compaction
