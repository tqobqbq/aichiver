"""Unified oneof (§4.3 方案 D′): one mechanism for page-level and region-level multi-form."""

import json

import pytest

from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.contracts import (
    OneOfRecordSchemaContract,
    RecordSchemaContract,
    TemplateContract,
)
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    assert_record_view,
    project_record_view,
)
from webarchiver.site_ai.template_tree import assert_extract, render
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal
from webarchiver.site_ai.template_tree.tool import merge_page_codecs, render_codec_preview


def _root_oneof_template(meta=None):
    return Template(
        parts=[
            Hole(field="page", kind="oneof", arms=[
                ("grid", Template(parts=[
                    '<html><body><div class="grid"><h1>', Hole(field="title"),
                    '</h1><span class="price">', Hole(field="price"), "</span></div></body></html>",
                ])),
                ("list", Template(parts=[
                    '<html><body><ul class="list"><li>', Hole(field="item"),
                    '</li></ul><p class="note">', Hole(field="note"), "</p></body></html>",
                ])),
            ]),
        ],
        meta=meta or {},
    )


def _shared_chrome_oneof_template(meta=None):
    return Template(
        parts=[
            '<header><b class="site">',
            Hole(field="site"),
            "</b></header><main>",
            Hole(field="page", kind="oneof", arms=[
                ("article", Template(parts=[
                    "<article><h1>", Hole(field="title"), "</h1></article>",
                ])),
                ("table", Template(parts=[
                    "<table><tr><td>", Hole(field="cell"), "</td></tr></table>",
                ])),
            ]),
            '</main><footer lang="',
            Hole(field="locale"),
            '">done</footer>',
        ],
        meta=meta or {},
    )


_GRID_PAGE = '<html><body><div class="grid"><h1>Lamp</h1><span class="price">$5</span></div></body></html>'
_LIST_PAGE = '<html><body><ul class="list"><li>Bolt</li></ul><p class="note">bulk</p></body></html>'


def _internal_oneof_codec() -> str:
    return to_codec_html(Template(parts=[
        "<html><body><h1>", Hole(field="title"), "</h1>",
        Hole(field="media", kind="oneof", arms=[
            ("video", Template(parts=['<video src="', Hole(field="src"), '"></video>'])),
            ("image", Template(parts=['<img alt="', Hole(field="alt"), '">'])),
        ]),
        "<footer>done</footer></body></html>",
    ]))


def test_root_oneof_extracts_both_forms_and_renders_bytes_back():
    plan = compile_codec_html(to_codec_html(_root_oneof_template()))
    for page, form, fields in (
        (_GRID_PAGE, "grid", {"title": "Lamp", "price": "$5"}),
        (_LIST_PAGE, "list", {"item": "Bolt", "note": "bulk"}),
    ):
        result = assert_extract(plan, page)
        assert result.status == "ok"
        assert result.extracted == {"page": {"form": form, **fields}}
        assert render(plan, result.extracted) == page          # byte round-trip per arm (§4.3-⑦)
        assert render(plan.template, result.extracted) == page  # template walk agrees with plan walk


def test_shared_chrome_top_level_oneof_derives_form_schemas_and_contract():
    prepared = prepare_codec_template(
        _shared_chrome_oneof_template(meta={
            "record_identity": {"render_key": "site"},
            "runtime_asserts": {"body_not_empty": False},
        }),
        apex_hostname="shop.example",
    )
    forms = prepared.meta["record_schema"]["oneof_forms"]
    assert set(forms) == {"article", "table"}
    assert forms["article"]["required_fields"] == ["source_url", "site", "title", "locale"]
    assert forms["table"]["required_fields"] == ["source_url", "site", "cell", "locale"]

    plan = compile_codec_html(to_codec_html(prepared))
    contract = TemplateContract.from_template(plan)
    pages = (
        (
            '<header><b class="site">Docs</b></header><main><article><h1>Guide</h1></article>'
            '</main><footer lang="en">done</footer>',
            {"site": "Docs", "page": {"form": "article", "title": "Guide"}, "locale": "en"},
        ),
        (
            '<header><b class="site">Shop</b></header><main><table><tr><td>Bolt</td></tr></table>'
            '</main><footer lang="de">done</footer>',
            {"site": "Shop", "page": {"form": "table", "cell": "Bolt"}, "locale": "de"},
        ),
    )
    for html, expected in pages:
        result = assert_extract(plan, html)
        assert result.status == "ok"
        assert result.extracted == expected
        assert render(plan, result.extracted) == html
        assert_record_view({"source_url": "https://shop.example/x", **result.extracted}, contract)


def test_root_oneof_alien_page_is_route_mismatch_with_arm_leads():
    plan = compile_codec_html(to_codec_html(_root_oneof_template()))
    result = assert_extract(plan, "<html><body><table><td>?</td></table></body></html>")
    assert result.status == "route_mismatch"
    assert result.extracted == {}
    [item] = result.drift
    assert (item.field, item.kind, item.reason) == ("page", "route", "no_form_anchor")
    assert len(item.expected) == 2                             # each arm's lead, head bytes
    assert all(lead and len(lead) <= 48 for lead in item.expected)


def test_internal_oneof_matches_each_form_and_drifts_on_a_third_shape():
    plan = compile_codec_html(_internal_oneof_codec())
    video = '<html><body><h1>T</h1><video src="v.mp4"></video><footer>done</footer></body></html>'
    image = '<html><body><h1>T</h1><img alt="pic"><footer>done</footer></body></html>'
    for page, media in ((video, {"form": "video", "src": "v.mp4"}), (image, {"form": "image", "alt": "pic"})):
        result = assert_extract(plan, page)
        assert result.status == "ok"
        assert result.extracted == {"title": "T", "media": media}
        assert render(plan, result.extracted) == page

    third = '<html><body><h1>T</h1><audio src="a.mp3"></audio><footer>done</footer></body></html>'
    result = assert_extract(plan, third)
    assert result.status == "drift"                            # known page, unknown region form → template work
    [item] = [d for d in result.drift if d.kind == "oneof"]
    assert item.reason == "no_form_matched"
    assert [attempt["form"] for attempt in item.observed] == ["video", "image"]
    assert all(attempt["reason"] == "form_anchor_absent" for attempt in item.observed)


def test_oneof_arm_unconsumed_tail_is_preserved_by_same_pass_residual() -> None:
    template = Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("article", Template(parts=[
            "<html><body><main><h1>", Hole(field="title"), "</h1></main>",
        ])),
        ("listing", Template(parts=[
            "<html><body><ul><li>", Hole(field="item"), "</li></ul>",
        ])),
    ])])
    page = "<html><body><main><h1>Title</h1></main><!-- edge --></body></html>\n"

    result = assert_extract(template, page)

    assert result.status == "ok" and not result.drift
    assert residual_round_trip_equal(
        render(template, result.extracted),
        page,
        result.residual,
        result.masks,
    )

def test_oneof_declaration_order_is_priority_and_loser_drift_is_discarded():
    codec = to_codec_html(Template(parts=[
        "<main>",
        Hole(field="block", kind="oneof", arms=[
            ("first", Template(parts=['<div class="x"><b>', Hole(field="a"), "</b></div>"])),
            ("second", Template(parts=['<div class="x"><i>', Hole(field="b"), "</i></div>"])),
        ]),
        "</main>",
    ]))
    plan = compile_codec_html(codec)
    result = assert_extract(plan, '<main><div class="x"><i>v</i></div></main>')
    assert result.status == "ok"                               # first arm probes, fails, leaves no page drift
    assert result.extracted == {"block": {"form": "second", "b": "v"}}


def test_oneof_nests_with_iterators_both_ways():
    codec = to_codec_html(Template(parts=[
        "<main>",
        Hole(field="page", kind="oneof", arms=[
            ("listing", Template(parts=[
                '<ul class="rows">',
                Hole(field="rows", kind="iter", item=Template(parts=[
                    "<li>",
                    Hole(field="cell", kind="oneof", arms=[
                        ("bold", Template(parts=["<b>", Hole(field="name"), "</b>"])),
                        ("plain", Template(parts=["<i>", Hole(field="name"), "</i>"])),
                    ]),
                    "</li>",
                ])),
                "</ul>",
            ])),
            ("empty", Template(parts=['<p class="none">nothing</p>'])),
        ]),
        "</main>",
    ]))
    plan = compile_codec_html(codec)
    page = '<main><ul class="rows"><li><b>x</b></li><li><i>y</i></li></ul></main>'
    result = assert_extract(plan, page)
    assert result.status == "ok"
    assert result.extracted == {"page": {"form": "listing", "rows": [
        {"cell": {"form": "bold", "name": "x"}},
        {"cell": {"form": "plain", "name": "y"}},
    ]}}
    assert render(plan, result.extracted) == page

    result = assert_extract(plan, '<main><p class="none">nothing</p></main>')
    assert result.status == "ok"
    assert result.extracted == {"page": {"form": "empty"}}


def test_codec_round_trip_is_a_fixed_point_and_registers_arm_hole_meta():
    template = _root_oneof_template()
    template.parts[0].arms[0][1].parts[1].presence = 0.5       # hole meta inside an arm survives the trip
    codec = to_codec_html(template)
    assert to_codec_html(from_codec_html(codec)) == codec
    parsed = from_codec_html(codec)
    [oneof] = parsed.holes()
    assert oneof.kind == "oneof"
    assert [name for name, _arm in oneof.arms] == ["grid", "list"]
    assert parsed.fields["page"].arms[0][1].parts[1].presence == 0.5


def test_form_marker_authoring_rules():
    def codec(body, holes=None):
        config = json.dumps({"codec_version": 1, "holes": holes or {}}, indent=1)
        return f'<script type="application/webarchiver+codec">\n{config}\n</script>\n{body}'

    with pytest.raises(ValueError, match="only legal directly inside"):
        from_codec_html(codec("<main>{{#form a}}<b>{{x}}</b>{{/form}}</main>"))
    with pytest.raises(ValueError, match="only.*#form.*blocks"):
        from_codec_html(codec("{{#oneof p}}<b>stray</b>{{#form a}}<b>{{x}}</b>{{/form}}{{#form b}}<i>{{y}}</i>{{/form}}{{/oneof}}"))
    with pytest.raises(ValueError, match="at least two form arms"):
        from_codec_html(codec("{{#oneof p}}{{#form a}}<b>{{x}}</b>{{/form}}{{/oneof}}"))
    with pytest.raises(ValueError, match="duplicate form name"):
        from_codec_html(codec("{{#oneof p}}{{#form a}}<b>{{x}}</b>{{/form}}{{#form a}}<i>{{y}}</i>{{/form}}{{/oneof}}"))
    with pytest.raises(ValueError, match="does not match open block"):
        from_codec_html(codec("{{#oneof p}}{{#form a}}<b>{{x}}</b>{{/oneof}}{{/form}}"))

    lenient = codec("{{#oneof p}}\n  {{#form a}}<b>{{x}}</b>{{/form}}\n  {{#form b}}<i>{{y}}</i>{{/form}}\n{{/oneof}}")
    parsed = from_codec_html(lenient)                          # whitespace separators are legal and insignificant
    assert [name for name, _arm in parsed.fields["p"].arms] == ["a", "b"]
    assert to_codec_html(from_codec_html(to_codec_html(parsed))) == to_codec_html(parsed)


def test_plan_rejects_unanchored_oneof_arms_and_accepts_root_oneof_without_top_literal():
    def codec(body):
        config = json.dumps({"codec_version": 1, "holes": {}}, indent=1)
        return f'<script type="application/webarchiver+codec">\n{config}\n</script>\n{body}'

    with pytest.raises(ValueError, match="oneof_arm_unanchored: p.a"):
        compile_codec_html(codec("{{#oneof p}}{{#form a}}{{x}}<b>k</b>{{/form}}{{#form b}}<i>{{y}}</i>{{/form}}{{/oneof}}"))
    plan = compile_codec_html(codec("{{#oneof p}}{{#form a}}<b>{{x}}</b>{{/form}}{{#form b}}<i>{{y}}</i>{{/form}}{{/oneof}}"))
    assert plan.template.fields["p"].kind == "oneof"           # root oneof needs no top-level literal (§4.3-⑤)


def test_merge_page_codecs_assembles_a_working_root_oneof():
    grid = to_codec_html(Template(
        parts=['<html><body><div class="grid"><h1>', Hole(field="title"), "</h1></div></body></html>"],
        page_type="grid-page", sample_count=3, confidence=0.9, url_patterns=("/g/*",),
        meta={"record_schema": {"record_type": "grid", "key_fields": ["title"]}, "defaults": {"ad": "x"}},
    ))
    listing = to_codec_html(Template(
        parts=['<html><body><ul class="list"><li>', Hole(field="item"), "</li></ul></body></html>"],
        page_type="list-page", sample_count=2, confidence=0.8, url_patterns=("/l/*",),
        meta={"record_schema": {"record_type": "list", "key_fields": ["item"]}, "defaults": {"footer": "y"}},
    ))
    out = merge_page_codecs([grid, listing], ["grid", "list"])
    assert out["status"] == "ok"
    plan = compile_codec_html(out["codec_html"])
    assert plan.meta["record_schema"] == {"oneof_forms": {
        "grid": {"record_type": "grid", "key_fields": ["title"]},
        "list": {"record_type": "list", "key_fields": ["item"]},
    }}
    assert plan.meta["defaults"] == {"ad": "x", "footer": "y"}
    grid_page = '<html><body><div class="grid"><h1>Lamp</h1></div></body></html>'
    list_page = '<html><body><ul class="list"><li>Bolt</li></ul></body></html>'
    for page, form in ((grid_page, "grid"), (list_page, "list")):
        result = assert_extract(plan, page)
        assert result.status == "ok"
        assert result.extracted["page"]["form"] == form
        assert render(plan, result.extracted) == page
    [digest_row] = out["region_digest"]
    assert digest_row["role"] == "form_variants"
    assert [form["form"] for form in digest_row["forms"]] == ["grid", "list"]


def test_root_oneof_governance_preserves_form_schemas_through_runtime_contract():
    common = {"runtime_asserts": {"body_not_empty": False}}
    grid = to_codec_html(Template(
        parts=['<main class="grid"><h1>', Hole(field="title"), "</h1></main>"],
        meta={
            **common,
            "record_schema": {"record_type": "grid", "key_fields": ["title"]},
        },
    ))
    listing = to_codec_html(Template(
        parts=['<main class="list"><p>', Hole(field="item"), "</p></main>"],
        meta={
            **common,
            "record_schema": {"record_type": "listing", "key_fields": ["item"]},
        },
    ))
    merged = merge_page_codecs([grid, listing], ["grid", "list"])
    prepared = prepare_codec_template(from_codec_html(merged["codec_html"]), apex_hostname="shop.example")
    plan = compile_codec_html(to_codec_html(prepared))
    contract = TemplateContract.from_template(plan)

    assert isinstance(contract.record_schema, OneOfRecordSchemaContract)
    assert prepared.meta["record_schema"] == {
        "oneof_forms": {
            "grid": {
                "record_type": "grid",
                "required_fields": ["source_url", "title"],
                "optional_fields": [],
                "key_fields": ["title"],
            },
            "list": {
                "record_type": "listing",
                "required_fields": ["source_url", "item"],
                "optional_fields": [],
                "key_fields": ["item"],
            },
        },
    }
    assert_record_view({"form": "grid", "source_url": "https://shop.example/g/1", "title": "Lamp"}, contract)
    assert_record_view(
        {"source_url": "https://shop.example/l/1", "page": {"form": "list", "item": "Bolt"}},
        contract,
    )


def test_root_oneof_public_record_projection_renders_each_form():
    template = prepare_codec_template(
        _root_oneof_template(
            meta={
                "record_schema": {
                    "oneof_forms": {
                        "grid": {
                            "record_type": "grid",
                            "required_fields": ["source_url", "title", "price"],
                            "key_fields": ["source_url"],
                        },
                        "list": {
                            "record_type": "list",
                            "required_fields": ["source_url", "item", "note"],
                            "key_fields": ["source_url"],
                        },
                    }
                },
                "runtime_asserts": {"body_not_empty": False},
            }
        ),
        apex_hostname="shop.example",
    )
    plan = compile_codec_html(to_codec_html(template), cache=False)
    contract = TemplateContract.from_template(plan)

    for page, form in ((_GRID_PAGE, "grid"), (_LIST_PAGE, "list")):
        extracted = assert_extract(plan, page).extracted
        public = project_record_view(
            {"source_url": f"https://shop.example/{form}/1", **extracted},
            contract,
        )

        assert public["form"] == form
        assert "page" not in public
        assert render(plan, contract.codec_render_record(public)) == page


def test_identical_schema_root_oneof_keeps_form_through_public_render_boundary():
    common_meta = {
        "record_schema": {
            "record_type": "article",
            "required_fields": ["source_url", "title"],
            "optional_fields": [],
            "key_fields": ["source_url"],
        },
        "runtime_asserts": {"body_not_empty": False},
    }
    card = to_codec_html(
        Template(
            parts=['<article class="card"><h1>', Hole(field="title"), "</h1></article>"],
            meta=common_meta,
        )
    )
    feature = to_codec_html(
        Template(
            parts=['<article class="feature"><h1>', Hole(field="title"), "</h1></article>"],
            meta=common_meta,
        )
    )
    merged = merge_page_codecs([card, feature], ["card", "feature"])
    template = prepare_codec_template(
        from_codec_html(merged["codec_html"]),
        apex_hostname="news.example",
    )
    plan = compile_codec_html(to_codec_html(template), cache=False)
    contract = TemplateContract.from_template(plan)

    assert isinstance(contract.record_schema, RecordSchemaContract)
    for page, form in (
        ('<article class="card"><h1>Alpha</h1></article>', "card"),
        ('<article class="feature"><h1>Beta</h1></article>', "feature"),
    ):
        public = project_record_view(
            {
                "source_url": f"https://news.example/{form}/1",
                **assert_extract(plan, page).extracted,
            },
            contract,
        )

        assert public == {
            "source_url": f"https://news.example/{form}/1",
            "form": form,
            "title": "Alpha" if form == "card" else "Beta",
        }
        assert render(plan, contract.codec_render_record(public)) == page


def test_root_oneof_runtime_schema_selection_fails_closed():
    template = _root_oneof_template(meta={
        "record_schema": {
            "oneof_forms": {
                "grid": {
                    "record_type": "grid",
                    "required_fields": ["source_url", "title", "price"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "list": {
                    "record_type": "list",
                    "required_fields": ["source_url", "item", "note"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
            },
        },
        "runtime_asserts": {"body_not_empty": False},
    })
    contract = TemplateContract.from_template(prepare_codec_template(template, apex_hostname="shop.example"))

    for record, message in (
        ({"source_url": "u"}, "requires an explicit record form"),
        ({"form": "detail", "source_url": "u"}, "is not declared"),
        (
            {"form": "grid", "source_url": "u", "page": {"form": "list", "item": "Bolt", "note": "bulk"}},
            "ambiguous",
        ),
    ):
        with pytest.raises(SiteAiAssertionError, match="does not select a valid record form") as exc:
            assert_record_view(record, contract)
        assert message in exc.value.evidence["record_schema_error"]


def test_root_oneof_governance_rejects_unanchored_or_mismatched_forms():
    unanchored = Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("grid", Template(parts=[Hole(field="title"), "</h1>"])),
        ("list", Template(parts=["<p>", Hole(field="item"), "</p>"])),
    ])])
    with pytest.raises(SitePackageError, match="oneof_arm_unanchored: page.grid"):
        prepare_codec_template(unanchored, apex_hostname="shop.example")

    mismatched = _root_oneof_template(meta={
        "record_schema": {
            "oneof_forms": {
                "grid": {
                    "record_type": "grid",
                    "required_fields": ["source_url", "item"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "list": {
                    "record_type": "list",
                    "required_fields": ["source_url", "item", "note"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
            },
        },
    })
    with pytest.raises(SitePackageError, match=r"oneof_forms\.grid references unknown codec fields: \['item'\]"):
        prepare_codec_template(mismatched, apex_hostname="shop.example")


def test_oneof_forms_require_exactly_one_direct_top_level_record_oneof():
    schema = {
        "oneof_forms": {
            "a": {
                "record_type": "a",
                "required_fields": ["source_url", "value"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "b": {
                "record_type": "b",
                "required_fields": ["source_url", "value"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
        },
    }

    def choice(field: str) -> Hole:
        return Hole(field=field, kind="oneof", arms=[
            ("a", Template(parts=["<b>", Hole(field="value"), "</b>"])),
            ("b", Template(parts=["<i>", Hole(field="value"), "</i>"])),
        ])

    ambiguous = Template(parts=[choice("first"), choice("second")], meta={"record_schema": schema})
    nested = Template(
        parts=["<main>", Hole(field="region", kind="scope", body=Template(parts=[choice("page")])), "</main>"],
        meta={"record_schema": schema},
    )
    for template in (ambiguous, nested):
        with pytest.raises(SitePackageError, match="requires exactly one top-level record oneof"):
            prepare_codec_template(template, apex_hostname="shop.example")

        template.meta = {
            "record_schema": schema,
            "semantic_policy": {"useful_data": ["source_url"]},
            "extraction_engine": "codec",
        }
        with pytest.raises(ValueError, match="requires exactly one top-level record oneof"):
            TemplateContract.from_template(template)


def test_root_oneof_governance_rejects_unsafe_shared_or_malformed_schema():
    shared = _root_oneof_template(meta={
        "record_schema": {
            "record_type": "page",
            "required_fields": ["source_url", "title"],
            "optional_fields": [],
            "key_fields": ["source_url"],
        },
    })
    with pytest.raises(SitePackageError, match=r"required fields are absent from form list: \['title'\]"):
        prepare_codec_template(shared, apex_hostname="shop.example")

    malformed = _root_oneof_template(meta={"record_schema": {"oneof_forms": ["grid", "list"]}})
    with pytest.raises(SitePackageError, match="must map form names to schema objects"):
        prepare_codec_template(malformed, apex_hostname="shop.example")

    identity = _root_oneof_template(meta={
        "record_identity": {"source_url_field": "source_url", "render_key": "title"},
    })
    with pytest.raises(SitePackageError, match=r"record_identity references unknown codec fields: \['title'\]"):
        prepare_codec_template(identity, apex_hostname="shop.example")


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("form", "reserved discriminator"),
        ("page", "root oneof container"),
    ],
)
def test_root_oneof_governance_rejects_arm_field_collisions(field, message):
    template = Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("grid", Template(parts=["<h1>", Hole(field=field), "</h1>"])),
        ("list", Template(parts=["<p>", Hole(field="item"), "</p>"])),
    ])])

    with pytest.raises(SitePackageError, match=message):
        prepare_codec_template(template, apex_hostname="shop.example")


def test_root_oneof_record_asserts_must_target_shared_root_fields():
    arm_local = Template(
        parts=[Hole(field="page", kind="oneof", arms=[
            ("grid", Template(parts=["<h1>", Hole(field="left"), "</h1><b>", Hole(field="right"), "</b>"])),
            ("list", Template(parts=["<p>", Hole(field="left"), "</p><i>", Hole(field="right"), "</i>"])),
        ])],
        meta={"record_asserts": [{"assert": "equal", "fields": ["left", "right"]}]},
    )
    with pytest.raises(SitePackageError, match="shared root fields"):
        prepare_codec_template(arm_local, apex_hostname="shop.example")

    shared = Template(
        parts=[
            Hole(field="page", kind="oneof", arms=[
                ("grid", Template(parts=["<h1>grid</h1>"])),
                ("list", Template(parts=["<p>list</p>"])),
            ]),
            "<b>", Hole(field="left"), "</b><i>", Hole(field="right"), "</i>",
        ],
        meta={"record_asserts": [{"assert": "equal", "fields": ["left", "right"]}]},
    )
    plan = compile_codec_html(to_codec_html(prepare_codec_template(shared, apex_hostname="shop.example")))
    assert assert_extract(plan, "<h1>grid</h1><b>x</b><i>x</i>").status == "ok"
    assert assert_extract(plan, "<p>list</p><b>x</b><i>y</i>").status == "drift"


def test_merged_root_oneof_rejects_arm_local_record_asserts():
    meta = {"record_asserts": [{"assert": "equal", "fields": ["title", "mirror"]}]}
    grid = to_codec_html(Template(
        parts=["<h1>", Hole(field="title"), "</h1><b>", Hole(field="mirror"), "</b>"],
        meta=meta,
    ))
    listing = to_codec_html(Template(
        parts=["<p>", Hole(field="title"), "</p><i>", Hole(field="mirror"), "</i>"],
        meta=meta,
    ))
    with pytest.raises(ValueError, match="arm-local record_asserts"):
        merge_page_codecs([grid, listing], ["grid", "list"])


def test_historical_record_keys_select_the_oneof_form_schema():
    from webarchiver.site_ai.historical_acceptance import _resolve_acceptance_payload, record_key_fields

    meta = {
        "record_schema": {
            "oneof_forms": {
                "grid": {"key_fields": ["sku"]},
                "list": {"key_fields": ["slug", "locale"]},
            },
        },
    }
    assert record_key_fields(meta, form="grid") == ["sku"]
    assert record_key_fields(meta, form="list") == ["slug", "locale"]
    with pytest.raises(ValueError, match="record form is required"):
        record_key_fields(meta)

    payload, form = _resolve_acceptance_payload(
        meta,
        {"record": {"source_url": "u", "page": {"form": "grid", "sku": "A-1"}}},
    )
    assert form == "grid"
    assert payload["record"] == {"source_url": "u", "form": "grid", "sku": "A-1"}


def test_merge_page_codecs_rejects_bad_shapes_and_meta_conflicts():
    codec = to_codec_html(Template(
        parts=["<b>", Hole(field="x"), "</b>"],
        meta={"failure_policy": {"on_drift": "freeze"}},
    ))
    conflicting = to_codec_html(Template(
        parts=["<i>", Hole(field="y"), "</i>"],
        meta={"failure_policy": {"on_drift": "warn"}},
    ))
    with pytest.raises(ValueError, match="same length"):
        merge_page_codecs([codec], ["a", "b"])
    with pytest.raises(ValueError, match="at least two"):
        merge_page_codecs([codec], ["a"])
    with pytest.raises(ValueError, match="unique"):
        merge_page_codecs([codec, codec], ["a", "a"])
    with pytest.raises(ValueError, match="conflicts on failure_policy"):
        merge_page_codecs([codec, conflicting], ["a", "b"])


def test_render_codec_preview_uses_the_first_form_for_samples():
    preview = render_codec_preview(to_codec_html(_root_oneof_template()))
    assert preview["status"] == "ok"
    assert preview["record"]["page"]["form"] == "grid"
    assert '<div class="grid">' in preview["html"]
