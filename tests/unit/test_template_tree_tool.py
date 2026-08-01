from types import SimpleNamespace

import pytest

from webarchiver.site_ai import tools as tool_surface
from webarchiver.site_ai.template_tree import tool as codec_tools
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.tool import _region_digest, assert_codec, induce_page_codec, render_codec_preview


def _article(title, author, body, tags):
    lis = "".join(f"<li>{t}</li>" for t in tags)
    return (
        f'<html><body><nav><a href="/">Home</a></nav>'
        f'<main><h1>{title}</h1><span class="author">{author}</span>'
        f'<article><p>{body}</p></article><ul>{lis}</ul></main>'
        f"<footer>(c) Example</footer></body></html>"
    )


def _samples(n=6):
    return [
        {
            "url": f"https://x.com/p/{i}",
            "html": _article(
                f"Title {i} unique",
                f"Auth{i}",
                f"Body {i} long enough text here now.",
                [f"t{j}" for j in range(3)],
            ),
        }
        for i in range(n)
    ]


def test_induce_page_codec_returns_artifact_and_digest():
    out = induce_page_codec(_samples())

    assert out["status"] == "ok"
    assert out["unified"] is True
    assert out["form_count"] == 0
    assert out["form_names"] == []
    assert out["structural_decisions"] == []
    assert "page_type" not in out and "page_type_count" not in out
    assert out["codec_html"].startswith('<script type="application/webarchiver+codec">')
    fields = {row["field"]: row for row in out["region_digest"]}
    assert fields["h1"]["samples"]
    assert fields["h1"]["address"].endswith("#var:h1")
    assert "main:1/h1:1" in fields["h1"]["address"]
    assert fields["h1"]["role"] == "title"
    assert fields["h1"]["address_parts"][-1] == {"tag": "h1", "classes": [], "sibling_index": 1, "key": "h1"}
    assert fields["h1"]["field_path"] == "h1"
    assert fields["h1"]["assert_depth"] == "deep"
    assert out["samples_used"] == 6


def test_region_digest_address_is_structural_not_item_count_indexed():
    base = induce_page_codec(_samples())["region_digest"]
    more_tags = [
        {
            "url": f"https://x.com/p/{i}",
            "html": _article(
                f"Title {i} unique",
                f"Auth{i}",
                f"Body {i} long enough text here now.",
                [f"t{j}" for j in range(2 + i % 4)],
            ),
        }
        for i in range(6)
    ]
    varied = induce_page_codec(more_tags)["region_digest"]

    base_h1 = next(row for row in base if row["field"] == "h1")
    varied_h1 = next(row for row in varied if row["field"] == "h1")
    assert base_h1["address"] == varied_h1["address"]
    assert "#var:h1" in base_h1["address"]


def test_region_digest_summarizes_json_path_tree():
    t = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "data_paths": ["props.title", "items[0].sku", "payload~sku"],
                "constant": {"props.type": "product"},
                "decode": ["payload"],
            },
        ),
        "</script>",
    ])

    row = _region_digest(t)[0]

    assert row["role"] == "json_carrier"
    tree = row["json_paths"]["tree"]
    assert tree["props"]["title"]["_roles"] == ["data"]
    assert tree["props"]["type"]["_roles"] == ["constant"]
    assert tree["items"]["[0]"]["sku"]["_roles"] == ["data"]
    assert tree["payload"]["_roles"] == ["decode"]
    assert tree["payload"]["~"]["sku"]["_roles"] == ["data"]


def test_induce_page_codec_handles_no_parseable_samples():
    result = induce_page_codec([{"url": "u", "html": "   "}])

    assert result["status"] == "no_template"
    assert result["unified"] is False
    assert result["form_count"] == 0
    assert result["form_names"] == []


def test_induce_page_codec_fails_closed_if_induction_returns_multiple_templates(monkeypatch):
    templates = [
        Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"], page_type="article", sample_count=4),
        Template(parts=["<main><b>", Hole(field="sku"), "</b></main>"], page_type="product", sample_count=2),
    ]
    monkeypatch.setattr(codec_tools, "induce", lambda _samples: templates)

    result = induce_page_codec(_samples())

    assert result == {
        "status": "induction_contract_violation",
        "reason": "expected_one_unified_template",
        "template_count": 2,
        "sample_count": len(_samples()),
        "unified": False,
        "form_count": 0,
        "form_names": [],
        "structural_decisions": [],
    }


def test_induce_page_codec_reports_explicit_forms_and_structural_decisions(monkeypatch):
    decisions = [{"field": "page", "decision": "oneof", "forms": ["article", "product"]}]
    template = Template(
        parts=[Hole(field="page", kind="oneof", arms=[
            ("article", Template(parts=["<h1>", Hole(field="title"), "</h1>"])),
            ("product", Template(parts=["<b>", Hole(field="sku"), "</b>"])),
        ])],
        sample_count=6,
        meta={"structural_decisions": decisions},
    )
    monkeypatch.setattr(codec_tools, "induce", lambda _samples: [template])

    result = induce_page_codec(_samples())

    assert result["status"] == "ok"
    assert result["unified"] is True
    assert result["form_count"] == 2
    assert result["form_names"] == ["article", "product"]
    assert result["structural_decisions"] == decisions
    assert "page_type" not in result and "candidates" not in result


def test_assert_codec_eats_the_artifact_for_self_check():
    codec = induce_page_codec(_samples())["codec_html"]
    clean = _article("Fresh New Title", "Zed", "Another body paragraph plenty long.", ["a", "b", "c"])

    assert assert_codec(codec, clean)["status"] == "ok"
    broken = clean.replace("<h1>Fresh New Title</h1>", "<h1></h1>")
    res = assert_codec(codec, broken)
    assert res["status"] == "extract_incomplete"
    assert any(d["field"] == "h1" for d in res["drift"])


def test_render_codec_preview_renders_with_supplied_or_sample_record():
    codec = induce_page_codec(_samples())["codec_html"]
    supplied = render_codec_preview(codec, {"h1": "Manual", "author": "Ada", "p": "Body", "ul_items": [{"li": "x"}]})
    assert supplied["status"] == "ok"
    assert "Manual" in supplied["html"]
    assert supplied["template_digest"]
    sample = render_codec_preview(codec)
    assert sample["status"] == "ok"
    assert sample["html"].strip()


def test_codec_tools_are_registered_without_old_template_aliases():
    definitions = tool_surface.site_ai_tool_definitions()
    names = {t["name"] for t in definitions}
    assert "induce_page_codec" in names
    assert "assert_codec" in names
    assert "render_codec_preview" in names
    assert "induce_page_template" not in names
    assert "assert_page_against_template" not in names
    induce_desc = next(t["description"] for t in definitions if t["name"] == "induce_page_codec")
    assert "same-number N.codec.html" in induce_desc
    assert "one unified" in induce_desc
    assert "Value differences never create forms" in induce_desc
    assert "package codec" not in induce_desc
    induce_schema = next(t["parameters"] for t in definitions if t["name"] == "induce_page_codec")
    assert "page_type" not in induce_schema["properties"]
    assert induce_schema["properties"]["output_path"]["pattern"] == "\\.codec\\.html$"
    assert induce_schema["properties"]["overwrite"]["default"] is False


def test_executor_dispatches_codec_tools(monkeypatch, tmp_path):
    from webarchiver.site_ai import tool_codec

    samples = [
        {**sample, "capture_id": index + 1}
        for index, sample in enumerate(_samples(2))
    ]
    monkeypatch.setattr(tool_codec, "_apex_html_samples", lambda _context, _limit: samples)
    monkeypatch.setattr(
        tool_codec,
        "_capture_html",
        lambda _context, _capture_id: _article(
            "Fresh New Title",
            "Zed",
            "Another body paragraph plenty long.",
            ["a", "b", "c"],
        ),
    )
    execute = tool_surface.build_site_ai_tool_executor(
        SimpleNamespace(
            phase="build",
            package_path=str(tmp_path),
            apex_hostname="x.com",
        )
    )

    induced = execute(
        "induce_page_codec",
        {"limit": 2, "output_path": "0.codec.html"},
    )
    assert induced["status"] == "ok"
    assert induced["unified"] is True
    assert "codec_html" not in induced
    codec_html = (tmp_path / "0.codec.html").read_text(encoding="utf-8")
    checked = execute("assert_codec", {"capture_id": 1, "codec_html": codec_html})
    assert checked["status"] == "ok"
    preview = execute(
        "render_codec_preview",
        {"codec_html": codec_html, "record": {"h1": "Preview"}},
    )
    assert preview["status"] == "ok" and "Preview" in preview["html"]
    assert execute("induce_page_template", {})["error"] == "unknown_tool"


def _relation_page(i):
    return (
        f'<html><body><main><b class="site">https://x{i}.example</b>'
        f'<i class="path">/p/{i}</i><a href="https://x{i}.example/p/{i}">go</a>'
        f"<h1>Item {i} Fine</h1><span class=\"slug\">item-{i}-fine</span></main></body></html>"
    )


def test_scan_codec_relations_reports_vocabulary_verified_candidates():
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.induce import induce as induce_templates
    from webarchiver.site_ai.template_tree.tool import scan_codec_relations

    samples = [{"html": _relation_page(i)} for i in range(6)]
    codec = to_codec_html(induce_templates(samples)[0])
    scan = scan_codec_relations(codec, samples)
    assert scan["status"] == "ok" and scan["sample_count"] == 6
    assert scan["vocabulary"]["slugify"] == [1, 1] and scan["vocabulary"]["concat"] == [0, None]
    by_field = {(row["field"], tuple(row["fields"])): row["fn"] for row in scan["derive_candidates"]}
    assert by_field[("slug", ("h1",))] == ["slugify", {"field": "h1"}]
    href_fn = by_field[("a_href", ("site", "path"))]
    assert href_fn == ["url_join", {"field": "site"}, {"field": "path"}]  # binary vocab scanned in order
    assert all(row["verified_on"] == 6 for row in scan["derive_candidates"])


def test_focused_relation_scan_matches_full_relations_touching_named_fields():
    from webarchiver.site_ai.template_tree.induce import induce as induce_templates
    from webarchiver.site_ai.template_tree.tool import scan_codec_relations

    samples = [{"html": _relation_page(i)} for i in range(6)]
    codec = to_codec_html(induce_templates(samples)[0])
    full = scan_codec_relations(codec, samples)
    focused = scan_codec_relations(codec, samples, fields=["site"])

    def touches_site(row):
        return row.get("field") == "site" or "site" in row.get("fields", [])

    assert focused["equal_pairs"] == [
        row for row in full["equal_pairs"] if touches_site(row)
    ]
    assert focused["derive_candidates"] == [
        row for row in full["derive_candidates"] if touches_site(row)
    ]
    assert any(
        row["field"] == "a_href" and row["fields"] == ["site", "path"]
        for row in focused["derive_candidates"]
    )


def _wide_relation_fixture(field_count):
    template = Template(
        parts=[
            "<main>",
            *[
                part
                for index in range(field_count)
                for part in (
                    f'<i data-field="{index}">',
                    Hole(field=f"field_{index}"),
                    "</i>",
                )
            ],
            "</main>",
        ]
    )
    samples = [
        {
            "html": "<main>"
            + "".join(
                f'<i data-field="{index}">value-{index}-{sample}</i>'
                for index in range(field_count)
            )
            + "</main>"
        }
        for sample in range(2)
    ]
    return to_codec_html(template), samples


def test_focused_relation_scan_bounds_transform_candidates_before_evaluation(
    monkeypatch: pytest.MonkeyPatch,
):
    field_count = 180
    codec, samples = _wide_relation_fixture(field_count)
    checked = 0

    def reject_relation(_spec, _sources, _expected):
        nonlocal checked
        checked += 1
        return False

    monkeypatch.setattr(codec_tools, "_relation_holds", reject_relation)
    result = codec_tools.scan_codec_relations(
        codec,
        samples,
        fields=["field_0", "field_1"],
    )

    assert result["status"] == "ok"
    assert result["derive_candidates"] == []
    assert checked < 4_000


def test_unfocused_relation_scan_fails_fast_for_large_extracted_field_sets(
    monkeypatch: pytest.MonkeyPatch,
):
    codec, samples = _wide_relation_fixture(180)

    def must_not_evaluate(*_args, **_kwargs):
        raise AssertionError("large unfocused scan reached relation evaluation")

    monkeypatch.setattr(codec_tools, "_relation_holds", must_not_evaluate)
    result = codec_tools.scan_codec_relations(codec, samples)

    assert result["status"] == "focused_fields_required"
    assert result["field_count"] == 180
    assert result["unfocused_field_limit"] == 128
    assert result["equal_pairs"] == []
    assert result["derive_candidates"] == []
    assert "Pass fields" in result["instruction"]


def test_scan_codec_relations_never_claims_from_one_sample_or_partial_equality():
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.induce import induce as induce_templates
    from webarchiver.site_ai.template_tree.tool import scan_codec_relations

    samples = [{"html": _relation_page(i)} for i in range(6)]
    codec = to_codec_html(induce_templates(samples)[0])
    single = scan_codec_relations(codec, samples[:1])
    assert single["equal_pairs"] == [] and single["derive_candidates"] == []  # one sample proves nothing

    def page(i, left, right):
        return f'<html><body><main><b class="l">{left}</b><i class="r">{right}</i><u>{i}</u></main></body></html>'
    pages = [{"html": page(i, f"v{i}", f"v{i}" if i == 0 else f"w{i}")} for i in range(6)]
    codec = to_codec_html(induce_templates(pages)[0])
    scan = scan_codec_relations(codec, pages)
    assert scan["equal_pairs"] == []              # equal on one page out of six is a coincidence, not a relation


def test_profile_codec_holes_reports_presence_and_distinct_counts():
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.induce import induce as induce_templates
    from webarchiver.site_ai.template_tree.tool import profile_codec_holes

    samples = [{"html": _relation_page(i)} for i in range(6)]
    codec = to_codec_html(induce_templates(samples)[0])
    profile = profile_codec_holes(codec, samples)
    assert profile["status"] == "ok" and profile["sample_count"] == 6
    h1 = next(row for row in profile["holes"] if row["field"] == "h1")
    assert h1["present_on"] == 6 and h1["distinct"] == 6
    assert h1["values"][0] == "Item 0 Fine" and len(h1["values"]) == 5   # bounded head, real values
    assert not h1["profile"]["volatile_shaped"]                          # prose is data, not junk


def test_profile_and_relation_tools_skip_samples_that_do_not_match_the_codec():
    from webarchiver.site_ai.template_tree.induce import induce as induce_templates
    from webarchiver.site_ai.template_tree.tool import profile_codec_holes, scan_codec_relations

    samples = [{"html": _relation_page(i)} for i in range(6)]
    alien = {"html": "<html><body><table><tr><td>foreign shape</td></tr></table></body></html>"}
    codec = to_codec_html(induce_templates(samples)[0])

    scan = scan_codec_relations(codec, [*samples, alien])
    assert scan["sample_count"] == 6
    assert scan["input_sample_count"] == 7
    assert scan["skipped_sample_count"] == 1
    assert scan["skipped_samples"][0]["status"] == "route_mismatch"
    by_field = {(row["field"], tuple(row["fields"])): row for row in scan["derive_candidates"]}
    assert by_field[("slug", ("h1",))]["verified_on"] == 6

    profile = profile_codec_holes(codec, [*samples, alien])
    assert profile["sample_count"] == 6
    assert profile["input_sample_count"] == 7
    assert profile["skipped_sample_count"] == 1
    h1 = next(row for row in profile["holes"] if row["field"] == "h1")
    assert h1["present_on"] == 6


def test_profile_uses_incomplete_records_and_reports_all_sample_statuses():
    from webarchiver.site_ai.template_tree.tool import profile_codec_holes

    template = Template(parts=[
        "<html><body><main><h1>",
        Hole(field="title"),
        "</h1><span>",
        Hole(field="slug"),
        "</span></main></body></html>",
    ])
    samples = [
        {"html": "<html><body><main><h1>Item Zero</h1><span>item-zero</span></main></body></html>"},
        {"html": "<html><body><main><h1></h1><span>item-one</span></main></body></html>"},
        {"html": "   "},
    ]

    profile = profile_codec_holes(to_codec_html(template), samples)

    assert profile["sample_count"] == 2
    assert profile["complete_sample_count"] == 1
    assert profile["partial_sample_count"] == 1
    assert profile["skipped_sample_count"] == 1
    assert profile["status_counts"] == {"blank_sample": 1, "extract_incomplete": 1, "ok": 1}
    assert profile["partial_samples"][0]["status"] == "extract_incomplete"
    slug = next(row for row in profile["holes"] if row["field"] == "slug")
    title = next(row for row in profile["holes"] if row["field"] == "title")
    assert slug["present_on"] == 2 and slug["distinct"] == 2
    assert title["present_on"] == 1


def test_relation_scan_uses_unaffected_fields_from_drift_records():
    from webarchiver.site_ai.template_tree.tool import scan_codec_relations

    template = Template(parts=[
        "<html><body><main><h1>",
        Hole(field="title"),
        "</h1><span>",
        Hole(field="slug"),
        "</span><b>",
        Hole(field="tail"),
        "</b><footer>fixed</footer></main></body></html>",
    ])

    def page(word: str, tail: str, footer: str = "fixed") -> dict[str, str]:
        slug = word.lower()
        return {
            "html": (
                f"<html><body><main><h1>{word}</h1><span>{slug}</span><b>{tail}</b>"
                f"<footer>{footer}</footer></main></body></html>"
            ),
        }

    samples = [page("Alpha", "a"), page("Beta", "b"), page("Gamma", "c", footer="changed")]
    scan = scan_codec_relations(to_codec_html(template), samples)

    assert scan["sample_count"] == 3
    assert scan["complete_sample_count"] == 2
    assert scan["partial_sample_count"] == 1
    assert scan["skipped_sample_count"] == 0
    assert scan["status_counts"] == {"drift": 1, "ok": 2}
    assert {"field": "slug", "fn": ["lower", {"field": "title"}], "fields": ["title"], "verified_on": 3} in scan["derive_candidates"]


def test_merge_and_relation_tools_are_reachable_through_the_executor():
    context = tool_surface.SiteAiToolContext(
        db=SimpleNamespace(), apex_domain_id=1, apex_hostname="x.com", phase="build"
    )
    execute = tool_surface.build_site_ai_tool_executor(context)
    result = execute("merge_page_codecs", {"codecs": ["x"], "form_names": ["a"]})
    assert result["status"] == "error"
    assert result["category"] == "validation_error"
    assert "unsupported arguments" in result["message"]
    names = {tool["name"] for tool in tool_surface.site_ai_tool_definitions()}
    assert {"merge_page_codecs", "profile_codec_holes", "scan_codec_relations"} <= names


def test_merge_page_codecs_rejects_arm_local_record_asserts_but_accepts_empty_lists():
    asserted = to_codec_html(Template(
        parts=["<h1>", Hole(field="title"), "</h1><b>", Hole(field="mirror"), "</b>"],
        meta={"record_asserts": [{"assert": "equal", "fields": ["title", "mirror"]}]},
    ))
    plain = to_codec_html(Template(
        parts=["<p>", Hole(field="item"), "</p>"],
        meta={"record_asserts": []},
    ))

    with pytest.raises(ValueError, match="arm-local record_asserts"):
        codec_tools.merge_page_codecs([asserted, plain], ["asserted", "plain"])
    merged = codec_tools.merge_page_codecs([plain, plain], ["first", "second"])
    assert merged["status"] == "ok"
    assert merged["unified"] is True
    assert merged["form_count"] == 2
    assert merged["form_names"] == ["first", "second"]


def test_merge_page_codecs_rejects_an_input_that_already_contains_oneof():
    unified = to_codec_html(Template(parts=[Hole(field="page", kind="oneof", arms=[
        ("article", Template(parts=["<h1>", Hole(field="title"), "</h1>"])),
        ("product", Template(parts=["<b>", Hole(field="sku"), "</b>"])),
    ])]))
    plain = to_codec_html(Template(parts=["<p>", Hole(field="item"), "</p>"]))

    with pytest.raises(ValueError, match="input form 'unified' already contains oneof"):
        codec_tools.merge_page_codecs([unified, plain], ["unified", "plain"])
