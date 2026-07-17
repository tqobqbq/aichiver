import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_lineage import load_package_manifest, prune_superseded_crawler_artifacts
from webarchiver.site_ai.package_materialization import materialize_site_package
from webarchiver.site_ai.package_paths import safe_apex_folder, site_packages_root, staging_packages_root
from webarchiver.site_ai.package_promotion import discard_review_package_files, promote_site_package_files
from webarchiver.db.session import Base
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


def _template() -> Template:
    return Template(
        page_type="article",
        url_patterns=("/articles/*",),
        meta={
            "apex_hostname": "example.com",
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title", "body"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title", "body"], "noise_even_if_variable": ["ads", "previous/next links"]},
        },
        parts=[
            "<main><article><h1>",
            Hole(field="title"),
            "</h1><section>",
            Hole(field="body", content_kind="rich_html"),
            "</section></article></main>",
        ],
    )


def _article_sample(title: str = "Title", body: str = "Body") -> str:
    return f"<main><article><h1>{title}</h1><section>{body}</section></article></main>"


def _round_trip_samples(*stems: str) -> dict[str, list[str]]:
    names = stems or ("0",)
    return {f"{stem}.codec.html": [_article_sample()] for stem in names}


def _author(tmp_path) -> dict[str, object]:
    draft = tmp_path / "draft"
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "0.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    (draft / "router.py").write_text("def route_url(url):\n    return ''\n", encoding="utf-8")
    (draft / "0.codec.html").write_text(to_codec_html(_template()), encoding="utf-8")
    return {"scripts": [str(draft / "0.py")], "codecs": [str(draft / "0.codec.html")], "router": str(draft / "router.py")}


def _write_author_template(tmp_path, template: Template) -> dict[str, object]:
    authored = _author(tmp_path)
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    return authored


def _simple_author(tmp_path) -> dict[str, object]:
    draft = tmp_path / "simple-draft"
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "0.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    (draft / "router.py").write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")
    (draft / "0.codec.html").write_text(
        to_codec_html(Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"], page_type="simple")),
        encoding="utf-8",
    )
    return {"scripts": [str(draft / "0.py")], "codecs": [str(draft / "0.codec.html")], "router": str(draft / "router.py")}


def _mock_db(script):
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.return_value = query
    return db


def _multi_script_db(*scripts):
    db = MagicMock()
    queries = []
    for script in scripts:
        query = MagicMock()
        query.filter.return_value.one_or_none.return_value = script
        queries.append(query)
    db.query.side_effect = queries
    return db


def test_safe_apex_folder_rejects_path_like_values() -> None:
    assert safe_apex_folder("HTTPS://Example.COM:443/path?q=1") == "example.com"


def test_materialize_copies_authored_files_and_dissolves_contract_into_template(tmp_path) -> None:
    authored = _author(tmp_path)
    script = SimpleNamespace(id=42, script_path=authored["scripts"][0])
    db = _mock_db(script)

    result = materialize_site_package(
        db,
        script_id=42,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="Example.COM",
        apex_domain_id=7,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec=_round_trip_samples(),
    )

    package_dir = tmp_path / "site_packages" / "42"
    manifest = load_package_manifest(package_dir)
    contract = load_template_contract(package_dir, script_path=package_dir / "0.py")

    assert result["package_kind"] == "site_ai_apex_package"
    assert result["target_script_id"] == 42
    assert manifest.script_id == 42
    assert result["script_path"] == str(package_dir / "0.py")
    assert script.script_path == result["script_path"]
    assert manifest.apex_hostname == "example.com"
    assert manifest.status == "staging"
    assert manifest.entrypoints == {"router": "router.py"}
    assert contract.record_schema.record_type == "article"
    assert contract.meta.extraction_engine == "codec"                       # D1: codec is the extractor
    assert set(contract.record_schema.required_fields) >= {"source_url", "title", "body"}   # schema = holes
    assert contract.semantic_policy.noise_even_if_variable == ["ads", "previous/next links"]   # authored policy preserved
    assert result["route_scripts"] == [
        {
            "script_id": 42,
            "script_path": str(package_dir / "0.py"),
            "package_relative_path": "0.py",
            "codec_relative_path": "0.codec.html",
        }
    ]
    assert result["codec_path"] == str(package_dir / "0.codec.html")
    assert result["codec_paths"] == [str(package_dir / "0.codec.html")]
    assert len(manifest.crawlers) == 1
    assert manifest.crawlers[0].script_id == 42
    assert manifest.crawlers[0].script == "0.py"
    assert manifest.crawlers[0].codec == "0.codec.html"
    assert (package_dir / "0.py").exists()
    assert (package_dir / "0.codec.html").exists()
    assert (package_dir / "router.py").exists()
    assert not (package_dir / "contracts").exists()
    assert not (package_dir / "templates").exists()
    assert not (package_dir / "contracts" / "template.json").exists()
    assert not (package_dir / "contracts" / "codec.html").exists()
    assert (package_dir / "0.codec.html").read_text(encoding="utf-8").startswith(
        '<script type="application/webarchiver+codec">'
    )
    assert not (package_dir / "contracts" / "extraction_contract.json").exists()
    assert not (package_dir / "assertions.py").exists()
    assert (package_dir / "scripts" / "migrations.py").exists()
    assert (package_dir / "notes" / "local_notes.md").exists()
    assert (tmp_path / "site_packages" / "global_prompt.md").exists()
    assert (tmp_path / "site_packages" / "global_notes.md").exists()


def test_materialize_copies_authored_plans_and_declares_manifest_plans(tmp_path) -> None:
    authored = _author(tmp_path)
    draft = Path(authored["scripts"][0]).parent
    (draft / "plans.py").write_text(
        "def full(ctx):\n    return None\n\n\ndef incremental(ctx):\n    return None\n",
        encoding="utf-8",
    )
    script = SimpleNamespace(id=55, script_path=authored["scripts"][0])

    materialize_site_package(
        _mock_db(script),
        script_id=55,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.com",
        apex_domain_id=8,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec=_round_trip_samples(),
        plans_module_path=str(draft / "plans.py"),
        plans={
            "plans.py:full": None,
            "plans.py:incremental": {
                "interval_seconds": 86400,
                "max_run_seconds": 300,
                "no_progress_seconds": 60,
            },
        },
    )

    package_dir = tmp_path / "site_packages" / "55"
    manifest = load_package_manifest(package_dir)
    assert (package_dir / "plans.py").exists()
    assert {plan.entry: plan.interval_seconds for plan in manifest.plans} == {
        "plans.py:full": None,
        "plans.py:incremental": 86400,
    }
    incremental = next(plan for plan in manifest.plans if plan.entry == "plans.py:incremental")
    assert incremental.max_run_seconds == 300
    assert incremental.no_progress_seconds == 60


def test_materialize_rejects_plans_without_authored_module(tmp_path) -> None:
    authored = _author(tmp_path)
    script = SimpleNamespace(id=56, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="plans registrations require an authored plans.py"):
        materialize_site_package(
            _mock_db(script),
            script_id=56,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec=_round_trip_samples(),
            plans={"plans.py:full": None},
        )


def test_materialize_rejects_plan_entry_not_referencing_authored_module(tmp_path) -> None:
    authored = _author(tmp_path)
    draft = Path(authored["scripts"][0]).parent
    (draft / "plans.py").write_text("def full(ctx):\n    return None\n", encoding="utf-8")
    script = SimpleNamespace(id=57, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="does not reference the authored module"):
        materialize_site_package(
            _mock_db(script),
            script_id=57,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec=_round_trip_samples(),
            plans_module_path=str(draft / "plans.py"),
            plans={"schedule.py:full": None},
        )


def test_materialize_records_explicit_multi_crawler_supersedes(tmp_path) -> None:
    draft = tmp_path / "multi-draft"
    draft.mkdir(parents=True, exist_ok=True)
    for stem in ("1", "2"):
        (draft / f"{stem}.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get'}\n", encoding="utf-8")
        (draft / f"{stem}.codec.html").write_text(to_codec_html(_template()), encoding="utf-8")
    (draft / "router.py").write_text("def route_url(url):\n    return '1.py'\n", encoding="utf-8")
    primary = SimpleNamespace(id=101, script_path=str(draft / "1.py"))
    secondary = SimpleNamespace(id=102, script_path=str(draft / "2.py"))

    materialize_site_package(
        _multi_script_db(primary, secondary),
        script_id=101,
        scripts=[str(draft / "1.py"), str(draft / "2.py")],
        codecs=[str(draft / "1.codec.html"), str(draft / "2.codec.html")],
        router_path=str(draft / "router.py"),
        apex_hostname="example.com",
        apex_domain_id=18,
        root=tmp_path / "site_packages",
        crawler_supersedes={"1.py": 51, "2": 52},
        round_trip_samples_by_codec=_round_trip_samples("1", "2"),
    )

    manifest = load_package_manifest(tmp_path / "site_packages" / "101")
    assert {row.script: row.supersedes for row in manifest.crawlers} == {"1.py": 51, "2.py": 52}


def test_materialize_rejects_unknown_crawler_supersedes_key(tmp_path) -> None:
    authored = _author(tmp_path)
    script = SimpleNamespace(id=42, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="unknown authored crawler"):
        materialize_site_package(
            _mock_db(script),
            script_id=42,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=19,
            root=tmp_path / "site_packages",
            crawler_supersedes={"9.py": 77},
        )


def test_materialize_requires_round_trip_samples(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    script = SimpleNamespace(id=141, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="missing round-trip samples for 0.codec.html"):
        materialize_site_package(
            _mock_db(script),
            script_id=141,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=16,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_unbound_json_decode_path(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    template = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="json",
            embedded_align={"data_paths": ["payload~id"], "constant": {}, "decode": []},
        ),
        "</script>",
    ])
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=147, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="decoded path lacks matching decode base"):
        materialize_site_package(
            _mock_db(script),
            script_id=147,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=20,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_unbound_json_decode_volatile_path(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    template = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "data_paths": [],
                "constant": {},
                "decode": [],
                "volatile_paths": {"payload~buildId": "build_id"},
            },
        ),
        "</script>",
    ])
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=149, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="decoded path lacks matching decode base"):
        materialize_site_package(
            _mock_db(script),
            script_id=149,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=22,
            root=tmp_path / "site_packages",
        )


def test_materialize_accepts_json_volatile_path_without_volatile_hole(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    template = Template(
        parts=[
            "<main><script>",
            Hole(
                field="data",
                content_kind="rich_html",
                embedded="json",
                embedded_align={
                    "constant": {"kind": "product"},
                    "data_paths": [],
                    "volatile_paths": {"buildId": "build_id"},
                    "decode": [],
                },
            ),
            "</script></main>",
        ],
        meta={
            "record_schema": {
                "record_type": "product",
                "required_fields": ["source_url"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["source_url"]},
            "volatiles": {"build_id": {"type": "string", "charset": "hex", "min_len": 4}},
        },
    )
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=150, script_path=authored["scripts"][0])

    result = materialize_site_package(
        _mock_db(script),
        script_id=150,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.com",
        apex_domain_id=23,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec={
            "0.codec.html": ['<main><script>{"kind":"product","buildId":"a1B2"}</script></main>']
        },
    )

    assert Path(result["codec_path"]).exists()


def test_materialize_rejects_embedded_json_without_align_plan(tmp_path) -> None:
    template = Template(
        parts=[
            '<main><script id="__NEXT_DATA__" type="application/json">',
            Hole(field="carrier", content_kind="rich_html", embedded="__NEXT_DATA__"),
            "</script></main>",
        ],
        meta={
            "record_schema": {
                "record_type": "page",
                "required_fields": ["source_url"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["source_url"]},
        },
    )
    authored = _simple_author(tmp_path)
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=42, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="lacks structural align plan"):
        materialize_site_package(
            _mock_db(script),
            script_id=42,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=7,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={
                "0.codec.html": ['<main><script id="__NEXT_DATA__" type="application/json">{"id":42}</script></main>']
            },
        )


def test_materialize_rejects_json_decode_chain_over_supported_depth(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    template = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="json",
            embedded_align={"data_paths": ["payload~nested~id"], "constant": {}, "decode": ["payload"]},
        ),
        "</script>",
    ])
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=148, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="decode chain exceeds supported depth"):
        materialize_site_package(
            _mock_db(script),
            script_id=148,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=21,
            root=tmp_path / "site_packages",
        )


def test_materialize_accepts_codec_round_trip_samples(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    script = SimpleNamespace(id=142, script_path=authored["scripts"][0])

    result = materialize_site_package(
        _mock_db(script),
        script_id=142,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.com",
        apex_domain_id=17,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec={"0": ["<main><h1>Hello</h1></main>"]},
    )

    assert Path(result["codec_path"]).exists()


def test_materialize_accepts_masked_scope_round_trip_samples(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    scoped = Template(parts=['<div class="ad"><span>', Hole(field="ad_text"), "</span></div>"])
    template = Template(
        parts=[
            "<main><h1>",
            Hole(field="title"),
            "</h1>",
            Hole(field="scope", kind="scope", body=scoped, assert_depth="structure"),
            "</main>",
        ],
        page_type="simple",
    )
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=146, script_path=authored["scripts"][0])

    result = materialize_site_package(
        _mock_db(script),
        script_id=146,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.com",
        apex_domain_id=21,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec={
            "0.codec.html": ['<main><h1>Hello</h1><div class="ad"><span>live ad</span></div></main>'],
        },
    )

    assert Path(result["codec_path"]).exists()


def test_materialize_rejects_codec_round_trip_sample_drift(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    script = SimpleNamespace(id=143, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="round-trip sample 0.*failed status"):
        materialize_site_package(
            _mock_db(script),
            script_id=143,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=18,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"0.codec.html": ["<main><h2>Wrong</h2></main>"]},
        )


def test_materialize_rejects_missing_round_trip_samples_when_gate_is_enabled(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    script = SimpleNamespace(id=144, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="missing round-trip samples for 0.codec.html"):
        materialize_site_package(
            _mock_db(script),
            script_id=144,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=19,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"1.codec.html": ["<main><h1>Hello</h1></main>"]},
        )


def test_materialize_rejects_empty_round_trip_sample_list_when_gate_is_enabled(tmp_path) -> None:
    authored = _simple_author(tmp_path)
    script = SimpleNamespace(id=145, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="missing round-trip samples for 0.codec.html"):
        materialize_site_package(
            _mock_db(script),
            script_id=145,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.com",
            apex_domain_id=20,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"0.codec.html": []},
        )


def test_materialize_rejects_missing_authored_script(tmp_path) -> None:
    authored = _author(tmp_path)
    script = SimpleNamespace(id=43, script_path=authored["scripts"][0])
    db = _mock_db(script)
    with pytest.raises(FileNotFoundError):
        materialize_site_package(
            db,
            script_id=43,
            scripts=[str(tmp_path / "missing.py")],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_invalid_derive_function(tmp_path) -> None:
    template = _template()
    template.parts.insert(2, Hole(field="slug", derive=["eval", {"field": "title"}]))
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=44, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="invalid derive"):
        materialize_site_package(
            _mock_db(script),
            script_id=44,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_invalid_derive_arity(tmp_path) -> None:
    template = _template()
    template.parts.insert(2, Hole(field="slug", derive=["slugify"]))
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=44, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="invalid derive"):
        materialize_site_package(
            _mock_db(script),
            script_id=44,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec=_round_trip_samples(),
        )


def test_materialize_rejects_meta_only_derive_without_derived_hole(tmp_path) -> None:
    template = _template()
    template.meta["derives"] = {"slug": {"fn": ["slugify", {"field": "title"}]}}
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=46, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="derive target is not a derived codec hole"):
        materialize_site_package(
            _mock_db(script),
            script_id=46,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_record_assert_unknown_field(tmp_path) -> None:
    template = _template()
    template.meta["record_asserts"] = [{"assert": "equal", "fields": ["title", "missing"], "tol": "exact"}]
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=45, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="record_asserts reference unknown fields"):
        materialize_site_package(
            _mock_db(script),
            script_id=45,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_accepts_json_projection_record_fields_in_governance(tmp_path) -> None:
    template = Template(
        page_type="product",
        parts=[
            "<main><h1>",
            Hole(field="title"),
            '</h1><script type="application/json">',
            Hole(
                field="data",
                content_kind="rich_html",
                embedded="json",
                embedded_align={
                    "constant": {"kind": "product"},
                    "data_paths": ["title", "price", "sku"],
                    "path_fields": {"title": "json_title"},
                    "string_parts": {
                        "sku": {
                            "chunks": [
                                {"lit": "SKU-"},
                                {"field": "sku_id"},
                            ]
                        }
                    },
                    "decode": [],
                },
            ),
            "</script></main>",
        ],
        meta={
            "record_schema": {
                "record_type": "product",
                "required_fields": ["source_url", "title", "json_title", "data.price", "sku_id"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title", "json_title", "data.price", "sku_id"]},
            "record_asserts": [{"assert": "equal", "fields": ["title", "json_title"], "tol": "exact"}],
        },
    )
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=48, script_path=authored["scripts"][0])

    result = materialize_site_package(
        _mock_db(script),
        script_id=48,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.org",
        apex_domain_id=9,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec={
            "0.codec.html": [
                '<main><h1>Boot</h1><script type="application/json">'
                '{"kind":"product","title":"Boot","price":42,"sku":"SKU-77"}'
                "</script></main>"
            ]
        },
    )

    assert Path(result["codec_path"]).exists()


def test_materialize_rejects_unstored_json_projection_field_in_schema(tmp_path) -> None:
    template = Template(
        page_type="product",
        parts=[
            "<main><script>",
            Hole(
                field="data",
                content_kind="rich_html",
                embedded="json",
                embedded_align={
                    "constant": {"kind": "product"},
                    "data_paths": ["price"],
                    "path_fields": {"title": "json_title"},
                    "string_parts": {
                        "sku": {
                            "chunks": [
                                {"lit": "SKU-"},
                                {"field": "sku_id"},
                            ]
                        }
                    },
                    "decode": [],
                },
            ),
            "</script></main>",
        ],
        meta={
            "record_schema": {
                "record_type": "product",
                "required_fields": ["source_url", "data.price", "json_title", "sku_id"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["product facts"]},
        },
    )
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=52, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="path_fields reference unprojected"):
        materialize_site_package(
            _mock_db(script),
            script_id=52,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=9,
            root=tmp_path / "site_packages",
        )


@pytest.mark.parametrize(
    ("align", "message"),
    [
        ({"constant": {}, "data_paths": "price", "decode": []}, "data_paths .* must be a list of strings"),
        ({"constant": {}, "data_paths": ["price"], "path_fields": {"title": "json_title"}, "decode": []}, "path_fields reference unprojected"),
        ({"constant": {}, "data_paths": ["price"], "string_parts": {"sku": {"chunks": [{"field": "sku_id"}]}}, "decode": []}, "string_parts reference unprojected"),
        ({"constant": {}, "data_paths": ["sku"], "string_parts": {"sku": {"chunks": [{"field": ""}]}}, "decode": []}, "field chunks must name a field"),
        ({"constant": {}, "data_paths": [], "volatile_paths": ["buildId"], "decode": []}, "volatile_paths .* must be an object"),
    ],
)
def test_materialize_rejects_malformed_json_projection_align(tmp_path, align, message) -> None:
    authored = _simple_author(tmp_path)
    template = Template(
        parts=[
            "<main><script>",
            Hole(field="data", content_kind="rich_html", embedded="json", embedded_align=align),
            "</script></main>",
        ],
        meta={
            "record_schema": {
                "record_type": "product",
                "required_fields": ["source_url"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["source_url"]},
        },
    )
    Path(authored["codecs"][0]).write_text(to_codec_html(template), encoding="utf-8")
    script = SimpleNamespace(id=53, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match=message):
        materialize_site_package(
            _mock_db(script),
            script_id=53,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=9,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_derive_unknown_field_reference(tmp_path) -> None:
    template = _template()
    template.parts.insert(2, Hole(field="slug", derive=["slugify", {"field": "missing"}]))
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=47, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="not stored codec fields"):
        materialize_site_package(
            _mock_db(script),
            script_id=47,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_derive_self_reference(tmp_path) -> None:
    template = _template()
    template.parts.insert(2, Hole(field="slug", derive=["identity", {"field": "slug"}]))
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=49, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="not stored codec fields"):
        materialize_site_package(
            _mock_db(script),
            script_id=49,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_record_identity_unknown_field(tmp_path) -> None:
    template = _template()
    template.meta["record_identity"] = {"source_url_field": "missing_url", "render_key": "source_url"}
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=50, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="record_identity references unknown codec fields"):
        materialize_site_package(
            _mock_db(script),
            script_id=50,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_volatile_meta_for_nonvolatile_hole(tmp_path) -> None:
    template = _template()
    template.meta["volatiles"] = {"title": {"type": "string"}}
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=48, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="not volatile holes"):
        materialize_site_package(
            _mock_db(script),
            script_id=48,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_unanchored_iterator(tmp_path) -> None:
    template = Template(
        page_type="list",
        meta={"semantic_policy": {"useful_data": ["item"]}},
        parts=[
            "<ul>",
            Hole(field="items", kind="iter", count=(1, 1, 3), item=Template(parts=[Hole(field="item")])),
            "</ul>",
        ],
    )
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=46, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="iterator_unanchored"):
        materialize_site_package(
            _mock_db(script),
            script_id=46,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_materialize_rejects_unanchored_optional(tmp_path) -> None:
    template = Template(
        page_type="detail",
        meta={"semantic_policy": {"useful_data": ["title", "promo"]}},
        parts=[
            "<main><h1>",
            Hole(field="title"),
            "</h1>",
            Hole(field="promo", kind="opt", presence=0.5, body=Template(parts=[Hole(field="promo_text")])),
            "</main>",
        ],
    )
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=46, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="optional_unanchored"):
        materialize_site_package(
            _mock_db(script),
            script_id=46,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"0.codec.html": ["<main><h1>Hello</h1></main>"]},
        )


def test_materialize_rejects_unanchored_scope(tmp_path) -> None:
    authored = _author(tmp_path)
    Path(authored["codecs"][0]).write_text(
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"detail","sample_count":1,"holes":{}}\n'
        '</script>\n'
        '<main><h1>{{title}}</h1>{{#scope self}}{{ad_text}}{{/scope}}</main>',
        encoding="utf-8",
    )
    script = SimpleNamespace(id=46, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="scope_unanchored"):
        materialize_site_package(
            _mock_db(script),
            script_id=46,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"0.codec.html": ["<main><h1>Hello</h1>anything</main>"]},
        )


def test_codec_governance_rejects_invalid_scope_controls() -> None:
    from webarchiver.site_ai.codec_governance import prepare_codec_template

    template = Template(parts=[
        "<main>",
        Hole(
            field="scope",
            kind="scope",
            assert_depth="wide",
            body=Template(parts=["<div>", Hole(field="title"), "</div>"]),
        ),
        "</main>",
    ])

    with pytest.raises(SitePackageError, match="invalid scope assert_depth"):
        prepare_codec_template(template, apex_hostname="example.org")


def test_materialize_rejects_anchorless_codec(tmp_path) -> None:
    template = Template(
        page_type="blob",
        meta={"semantic_policy": {"useful_data": ["body"]}},
        parts=[Hole(field="body", content_kind="rich_html")],
    )
    authored = _write_author_template(tmp_path, template)
    script = SimpleNamespace(id=46, script_path=authored["scripts"][0])

    with pytest.raises(SitePackageError, match="at least one literal anchor"):
        materialize_site_package(
            _mock_db(script),
            script_id=46,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"0.codec.html": ["anything at all"]},
        )


def test_promote_site_package_rejects_symlink_source(monkeypatch, tmp_path) -> None:
    source = tmp_path / "review" / "7"
    source.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (source / "leak.txt").symlink_to(outside)
    package = SimpleNamespace(package_path=str(source), apex_domain_id=7, script_id=7)
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")

    with pytest.raises(SitePackageError, match="symlink"):
        promote_site_package_files(MagicMock(), package=package)


@pytest.mark.parametrize(
    ("field", "mismatched_value", "message"),
    [
        ("script_id", 8, "manifest script_id does not match site package script_id"),
        ("apex_domain_id", 8, "manifest apex_domain_id does not match site package apex_domain_id"),
    ],
)
def test_promote_rejects_source_manifest_identity_mismatch(
    tmp_path,
    monkeypatch,
    field: str,
    mismatched_value: int,
    message: str,
) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    _result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    staged = staging_root / "9"
    manifest_path = staged / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[field] = mismatched_value
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    package = SimpleNamespace(package_path=str(staged), apex_domain_id=9, script_id=9)

    with pytest.raises(SitePackageError, match=message):
        promote_site_package_files(
            MagicMock(**{"query.return_value.all.return_value": []}),
            package=package,
        )

    assert not (site_packages_root() / "9").exists()
    assert package.package_path == str(staged)


def _materialize_into_staging(tmp_path, *, apex_domain_id: int, script_id: int | None = None):
    authored = _author(tmp_path)
    script = SimpleNamespace(id=51, script_path=authored["scripts"][0])
    db = _mock_db(script)
    staging_root = staging_packages_root() / "run-xyz"
    result = materialize_site_package(
        db,
        script_id=51,
        target_script_id=apex_domain_id if script_id is None else script_id,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.com",
        apex_domain_id=apex_domain_id,
        root=staging_root,
        round_trip_samples_by_codec=_round_trip_samples(),
    )
    return result, staging_root


def test_staging_root_keeps_production_untouched_and_reject_is_a_true_no_op(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)

    staged_dir = staging_root / "9"
    production_dir = site_packages_root() / "9"
    assert staged_dir.is_dir()
    assert Path(result["folder_path"]) == staged_dir
    assert not production_dir.exists()
    assert not site_packages_root().exists()

    package = SimpleNamespace(package_path=str(staged_dir), apex_domain_id=9, script_id=9)
    assert discard_review_package_files(package=package) is True
    assert not staged_dir.exists()
    assert not production_dir.exists()


def test_promote_copies_staging_into_production(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    _result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    staged_dir = staging_root / "9"
    package = SimpleNamespace(package_path=str(staged_dir), apex_domain_id=9, script_id=9)
    db = MagicMock()
    db.query.return_value.all.return_value = []
    backup = tmp_path / "promotion-backup"

    def make_backup(**_kwargs) -> str:
        backup.mkdir()
        return str(backup)

    monkeypatch.setattr("webarchiver.site_ai.package_promotion.tempfile.mkdtemp", make_backup)
    target = promote_site_package_files(db, package=package)

    assert target == site_packages_root() / "9"
    assert not backup.exists()
    assert target.is_dir()
    assert (target / "manifest.json").exists()
    assert (target / "0.py").exists()
    assert (target / "0.codec.html").exists()        # same-number codec promotes with the package
    assert not (target / "contracts" / "template.json").exists()
    assert not (target / "contracts" / "codec.html").exists()
    assert package.package_path == str(target)


def test_promote_does_not_overwrite_production_during_concurrent_publication(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    _result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    staged_dir = staging_root / "9"
    target = site_packages_root() / "9"
    target.mkdir(parents=True)
    original_router = b"# old production router\n"
    (target / "router.py").write_bytes(original_router)
    package = SimpleNamespace(package_path=str(staged_dir), apex_domain_id=9, script_id=9)
    from webarchiver.application.plan_process import (
        begin_package_publication,
        finish_package_publication,
    )

    token = begin_package_publication(target, 9)
    try:
        with pytest.raises(RuntimeError, match="already in progress"):
            promote_site_package_files(
                MagicMock(**{"query.return_value.all.return_value": []}),
                package=package,
            )
    finally:
        finish_package_publication(target, 9, token)

    assert (target / "router.py").read_bytes() == original_router
    assert not (target / "0.py").exists()
    assert package.package_path == str(staged_dir)


def test_promote_restores_files_when_outer_commit_fails(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    _result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    staged_dir = staging_root / "9"
    target = site_packages_root() / "9"
    target.mkdir(parents=True)
    original_router = b"# old production router\n"
    (target / "router.py").write_bytes(original_router)
    package = SimpleNamespace(package_path=str(staged_dir), apex_domain_id=9, script_id=9)

    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'promotion.sqlite'}", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    db = factory()
    try:
        from webarchiver.site_ai.package_promotion import atomic_site_package_promotion

        with atomic_site_package_promotion(db, package=package):
            assert (target / "router.py").read_bytes() != original_router
            assert package.package_path == str(target)
        # The filesystem is still in the new state before the caller's root
        # transaction resolves.  A failed commit followed by rollback must
        # restore the old package before opening the execution gate.
        assert (target / "router.py").read_bytes() != original_router
        event.listen(
            db,
            "before_commit",
            lambda _session: (_ for _ in ()).throw(RuntimeError("commit failed")),
            once=True,
        )
        with pytest.raises(RuntimeError, match="commit failed"):
            db.commit()
        from webarchiver.application.plan_process import package_publication_state

        assert package_publication_state(target, 9).publishing is True
        db.rollback()
        assert (target / "router.py").read_bytes() == original_router
        assert package.package_path == str(staged_dir)
        assert package_publication_state(target, 9).publishing is False
    finally:
        db.close()
        engine.dispose()


def test_promote_removes_retired_shared_contract_artifacts_from_existing_production(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    _result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    target = site_packages_root() / "9"
    (target / "contracts").mkdir(parents=True)
    (target / "contracts" / "template.json").write_text("{}", encoding="utf-8")
    (target / "contracts" / "codec.html").write_text("<main></main>", encoding="utf-8")
    package = SimpleNamespace(package_path=str(staging_root / "9"), apex_domain_id=9, script_id=9)

    promote_site_package_files(MagicMock(**{"query.return_value.all.return_value": []}), package=package)

    assert not (target / "contracts" / "template.json").exists()
    assert not (target / "contracts" / "codec.html").exists()
    assert not (target / "contracts").exists()


def test_promote_is_append_only_keeps_prior_numbered_scripts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    # First version (0.py) -> staging -> production.
    _r1, staging1 = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    promote_site_package_files(MagicMock(**{"query.return_value.all.return_value": []}), package=SimpleNamespace(package_path=str(staging1 / "9"), apex_domain_id=9, script_id=9))
    production = site_packages_root() / "9"
    assert (production / "0.py").exists()

    # A "change" is a NEW numbered script + a re-pointed router authored into a fresh staging area.
    draft2 = tmp_path / "draft2"
    draft2.mkdir(parents=True, exist_ok=True)
    (draft2 / "1.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 2}\n", encoding="utf-8")
    (draft2 / "router.py").write_text("def route_url(url):\n    return ''  # now points at 1.py\n", encoding="utf-8")
    (draft2 / "1.codec.html").write_text(to_codec_html(_template()), encoding="utf-8")
    script2 = SimpleNamespace(id=52, script_path=str(draft2 / "1.py"))
    staging2 = staging_packages_root() / "run-2"
    materialize_site_package(
        _mock_db(script2), script_id=52, target_script_id=9,
        scripts=[str(draft2 / "1.py")], codecs=[str(draft2 / "1.codec.html")],
        router_path=str(draft2 / "router.py"), apex_hostname="example.com", apex_domain_id=9, root=staging2,
        round_trip_samples_by_codec=_round_trip_samples("1"),
    )
    staged_manifest = load_package_manifest(staging2 / "9")
    assert staged_manifest.crawlers[0].supersedes == 51
    promote_site_package_files(MagicMock(**{"query.return_value.all.return_value": []}), package=SimpleNamespace(package_path=str(staging2 / "9"), apex_domain_id=9, script_id=9))

    # Append-only: both numbered scripts survive in production; router is overwritten (re-pointed).
    assert (production / "0.py").exists()
    assert (production / "0.codec.html").exists()
    assert (production / "1.py").exists()
    assert (production / "1.codec.html").exists()
    assert "points at 1.py" in (production / "router.py").read_text(encoding="utf-8")
    manifest = load_package_manifest(production)
    active = {row.script: row.active for row in manifest.crawlers}
    supersedes = {row.script: row.supersedes for row in manifest.crawlers}
    assert active == {"0.py": False, "1.py": True}
    assert supersedes == {"0.py": None, "1.py": 51}


def test_existing_zero_package_materializes_and_promotes_by_appending(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    production = site_packages_root() / "0"
    production.mkdir(parents=True)
    original_script = b"# immutable default crawler\n"
    original_codec = b"<script>immutable default codec</script>\n"
    (production / "0.py").write_bytes(original_script)
    (production / "0.codec.html").write_bytes(original_codec)
    (production / "router.py").write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")
    (production / "manifest.json").write_text(
        json.dumps(
            {
                "apex_hostname": "example.com",
                "apex_domain_id": 7,
                "script_id": 0,
                "status": "approved",
                "crawlers": [
                    {"script_id": 0, "script": "0.py", "codec": "0.codec.html"}
                ],
            }
        ),
        encoding="utf-8",
    )

    draft = tmp_path / "append-draft"
    draft.mkdir()
    (draft / "1.py").write_text(
        "def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 2}\n",
        encoding="utf-8",
    )
    (draft / "1.codec.html").write_text(to_codec_html(_template()), encoding="utf-8")
    (draft / "router.py").write_text("def route_url(url):\n    return '1.py'\n", encoding="utf-8")
    script = SimpleNamespace(id=52, script_path=str(draft / "1.py"))
    staging_root = staging_packages_root() / "append-zero"

    result = materialize_site_package(
        _mock_db(script),
        script_id=52,
        target_script_id=0,
        scripts=[str(draft / "1.py")],
        codecs=[str(draft / "1.codec.html")],
        router_path=str(draft / "router.py"),
        apex_hostname="example.com",
        apex_domain_id=7,
        root=staging_root,
        round_trip_samples_by_codec=_round_trip_samples("1"),
    )

    staged = staging_root / "0"
    staged_manifest = load_package_manifest(staged)
    assert result["target_script_id"] == 0
    assert staged_manifest.script_id == 0
    assert staged_manifest.crawlers[0].supersedes == 0
    assert not (staged / "0.py").exists()
    package = SimpleNamespace(package_path=str(staged), apex_domain_id=7, script_id=0)
    promote_site_package_files(
        MagicMock(**{"query.return_value.all.return_value": []}),
        package=package,
    )

    assert package.package_path == str(production)
    assert (production / "0.py").read_bytes() == original_script
    assert (production / "0.codec.html").read_bytes() == original_codec
    assert (production / "1.py").exists()
    assert (production / "1.codec.html").exists()
    assert "return '1.py'" in (production / "router.py").read_text(encoding="utf-8")


def test_promote_rejects_mutating_existing_numbered_artifacts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    _r1, staging1 = _materialize_into_staging(tmp_path, apex_domain_id=9, script_id=9)
    promote_site_package_files(
        MagicMock(**{"query.return_value.all.return_value": []}),
        package=SimpleNamespace(package_path=str(staging1 / "9"), apex_domain_id=9, script_id=9),
    )

    staging2 = staging_packages_root() / "run-mutating"
    source = staging1 / "9"
    staging2.mkdir(parents=True, exist_ok=True)
    package_dir = staging2 / "9"
    package_dir.mkdir(parents=True, exist_ok=True)
    for child in source.rglob("*"):
        if child.is_file():
            dest = package_dir / child.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(child.read_bytes())

    (package_dir / "0.py").write_text("def capture_url(**kwargs):\n    return {'changed': True}\n", encoding="utf-8")
    with pytest.raises(SitePackageError, match="immutable crawler artifact"):
        promote_site_package_files(
            MagicMock(**{"query.return_value.all.return_value": []}),
            package=SimpleNamespace(package_path=str(package_dir), apex_domain_id=9, script_id=9),
        )

    (package_dir / "0.py").write_bytes((site_packages_root() / "9" / "0.py").read_bytes())
    (package_dir / "0.codec.html").write_text("<script>changed codec</script>\n", encoding="utf-8")
    with pytest.raises(SitePackageError, match="immutable crawler artifact"):
        promote_site_package_files(
            MagicMock(**{"query.return_value.all.return_value": []}),
            package=SimpleNamespace(package_path=str(package_dir), apex_domain_id=9, script_id=9),
        )


def test_prune_superseded_crawler_artifacts_respects_lineage_and_dry_run(tmp_path) -> None:
    package_dir = tmp_path / "pkg"
    package_dir.mkdir()
    for stem in ("0", "1", "2"):
        (package_dir / f"{stem}.py").write_text(f"# {stem}\n", encoding="utf-8")
        (package_dir / f"{stem}.codec.html").write_text(f"<script>{stem}</script>\n", encoding="utf-8")
    manifest = {
        "apex_hostname": "example.com",
        "script_id": 3,
        "crawlers": [
            {"script_id": 1, "script": "0.py", "codec": "0.codec.html", "active": False},
            {"script_id": 2, "script": "1.py", "codec": "1.codec.html", "supersedes": 1, "active": False},
            {"script_id": 3, "script": "2.py", "codec": "2.codec.html", "supersedes": 2},
        ],
    }
    (package_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    preview = prune_superseded_crawler_artifacts(package_dir, keep=1, dry_run=True)
    assert preview["active"] == ["2"]
    assert preview["retained"] == ["1", "2"]
    assert preview["pruned"] == ["0"]
    assert set(preview["files"]) == {str(package_dir / "0.py"), str(package_dir / "0.codec.html")}
    assert (package_dir / "0.py").exists()


def test_prune_superseded_crawler_artifacts_prunes_old_inactive_lineage(tmp_path) -> None:
    package_dir = tmp_path / "pkg"
    package_dir.mkdir()
    for stem in ("0", "1", "2"):
        (package_dir / f"{stem}.py").write_text(f"# {stem}\n", encoding="utf-8")
        (package_dir / f"{stem}.codec.html").write_text(f"<script>{stem}</script>\n", encoding="utf-8")
    manifest = {
        "apex_hostname": "example.com",
        "script_id": 3,
        "crawlers": [
            {"script_id": 1, "script": "0.py", "codec": "0.codec.html", "active": False},
            {"script_id": 2, "script": "1.py", "codec": "1.codec.html", "supersedes": 1, "active": False},
            {"script_id": 3, "script": "2.py", "codec": "2.codec.html", "supersedes": 2},
        ],
    }
    (package_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = prune_superseded_crawler_artifacts(package_dir, keep=1, dry_run=False)
    assert result["pruned"] == ["0"]
    assert not (package_dir / "0.py").exists()
    assert not (package_dir / "0.codec.html").exists()
    assert (package_dir / "1.py").exists()
    assert (package_dir / "1.codec.html").exists()
    assert (package_dir / "2.py").exists()
