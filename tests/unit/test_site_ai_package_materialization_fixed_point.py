from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript
from webarchiver.db.session import Base
from webarchiver.site_ai.package_materialization import materialize_site_package
from webarchiver.site_ai.template_tree import assert_extract, render
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal


_NO_ACTIVE_CRAWL = {
    "worthwhile": False,
    "reason": "no evidence-backed periodic discovery value",
}


def _hole_signature(template: Template) -> list[tuple[str, str, str, object]]:
    return [
        (hole.field, hole.kind, hole.content_kind, hole.derive)
        for hole in template.walk_holes()
    ]


def test_materialization_preserves_codec_fixed_point_and_semantics(tmp_path) -> None:
    template = Template(
        page_type="product",
        sample_count=2,
        parts=[
            '<main data-kind="product"><h1>',
            Hole(field="title"),
            '</h1><a href="',
            Hole(field="href"),
            '">',
            Hole(
                field="title_copy",
                derive=["identity", {"field": "title"}],
            ),
            "</a></main>",
        ],
    )
    source_codec = to_codec_html(template)
    assert to_codec_html(from_codec_html(source_codec)) == source_codec

    draft = tmp_path / "draft"
    draft.mkdir()
    script_path = draft / "0.py"
    codec_path = draft / "0.codec.html"
    router_path = draft / "router.py"
    script_path.write_text("def capture_url(**kwargs):\n    return {'capture_id': 1}\n", encoding="utf-8")
    codec_path.write_text(source_codec, encoding="utf-8")
    router_path.write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")
    sample = '<main data-kind="product"><h1>Deck</h1><a href="/deck">Deck</a></main>'
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True, expire_on_commit=False)()
    try:
        apex = ApexDomain(
            id=9,
            apex_hostname="example.com",
            route_script_id=0,
        )
        script = CrawlerScript(
            id=81,
            script_path=str(script_path),
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        db.add_all([apex, script])
        db.commit()
        result = materialize_site_package(
            db,
            active_crawl=_NO_ACTIVE_CRAWL,
            script_id=script.id,
            scripts=[str(script_path)],
            codecs=[str(codec_path)],
            router_path=str(router_path),
            apex_hostname=apex.apex_hostname,
            apex_domain_id=apex.id,
            root=tmp_path / "site_packages",
            round_trip_samples_by_codec={"0.codec.html": [sample]},
        )
    finally:
        db.close()
        engine.dispose()

    materialized_codec = Path(result["codec_path"]).read_text(encoding="utf-8")
    assert to_codec_html(from_codec_html(materialized_codec)) == materialized_codec

    source_template = from_codec_html(source_codec)
    materialized_template = from_codec_html(materialized_codec)
    assert materialized_template.parts == source_template.parts
    assert [part for part in materialized_template.parts if isinstance(part, str)] == [
        part for part in source_template.parts if isinstance(part, str)
    ]
    assert _hole_signature(materialized_template) == _hole_signature(source_template)
    assert materialized_template.meta["derives"]["title_copy"]["fn"] == [
        "identity",
        {"field": "title"},
    ]
    assert materialized_template.meta["extraction_engine"] == "codec"

    for codec in (source_codec, materialized_codec):
        plan = compile_codec_html(codec, cache=False)
        extracted = assert_extract(plan, sample)
        assert extracted.status == "ok"
        assert extracted.extracted == {"title": "Deck", "href": "/deck"}
        assert residual_round_trip_equal(
            render(plan, extracted.extracted),
            sample,
            extracted.residual,
            extracted.masks,
        )
