from types import SimpleNamespace

from webarchiver.site_ai import tools as tool_surface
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
    assert out["page_type_count"] == 1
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
    assert induce_page_codec([{"url": "u", "html": "   "}])["status"] == "no_template"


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
    assert "package codec" not in induce_desc


def test_executor_dispatches_codec_tools(monkeypatch):
    from webarchiver.site_ai import tool_codec

    monkeypatch.setattr(tool_codec, "_apex_html_samples", lambda _context, _limit: _samples(2))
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
    execute = tool_surface.build_site_ai_tool_executor(SimpleNamespace())

    induced = execute("induce_page_codec", {"limit": 2})
    assert induced["status"] == "ok"
    checked = execute("assert_codec", {"capture_id": 1, "codec_html": induced["codec_html"]})
    assert checked["status"] == "ok"
    preview = execute("render_codec_preview", {"codec_html": induced["codec_html"], "record": {"h1": "Preview"}})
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
    from webarchiver.site_ai.template_tree.codec import to_codec_html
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


def test_merge_and_relation_tools_are_reachable_through_the_executor():
    context = tool_surface.SiteAiToolContext(db=SimpleNamespace(), apex_domain_id=1, apex_hostname="x.com")
    execute = tool_surface.build_site_ai_tool_executor(context)
    result = execute("merge_page_codecs", {"codecs": ["x"], "form_names": ["a"]})
    assert result["status"] == "error" and result["error"] == "invalid_arguments" or "at least two" in str(result)
    names = {tool["name"] for tool in tool_surface.site_ai_tool_definitions()}
    assert {"merge_page_codecs", "profile_codec_holes", "scan_codec_relations"} <= names
