from webarchiver.site_ai.template_tree.tool import (
    assert_codec,
    assert_page_against_template,
    extract_record,
    induce_page_codec,
    induce_page_template,
    render_record,
)
from webarchiver.site_ai.tools import site_ai_tool_definitions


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
        {"url": f"https://x.com/p/{i}", "html": _article(f"Title {i} unique", f"Auth{i}", f"Body {i} long enough text here now.", [f"t{j}" for j in range(3)])}
        for i in range(n)
    ]


def test_induce_tool_returns_compact_data_forward_view():
    out = induce_page_template(_samples())
    assert out["status"] == "ok" and out["page_type_count"] == 1
    template = out["templates"][0]
    assert template["confidence"] >= 0.9           # confidence is metadata (no hard gate)
    fields = {f["field"]: f for f in template["fields"]}
    assert "h1" in fields
    assert fields["h1"]["samples"]                 # real sample values shown to the LLM
    assert "hbs" not in template                   # compact view omits raw template unless asked


def test_induce_tool_full_tree_opt_in_exposes_hbs_and_sidecar():
    template = induce_page_template(_samples(), full_tree=True)["templates"][0]
    assert "{{h1}}" in template["hbs"]
    assert template["sidecar"]["schema"] == "g3-wrapper-v1"


def test_induce_tool_handles_no_parseable_samples():
    assert induce_page_template([{"url": "u", "html": "   "}])["status"] == "no_template"


def test_assert_tool_reports_ok_and_incomplete():
    samples = _samples()
    clean = _article("Fresh New Title", "Zed", "Another body paragraph plenty long.", ["a", "b", "c"])
    assert assert_page_against_template(samples, clean)["status"] == "ok"
    broken = clean.replace("<h1>Fresh New Title</h1>", "<h1></h1>")
    res = assert_page_against_template(samples, broken)
    assert res["status"] == "extract_incomplete"           # structure holds, required value empty
    assert any(d["field"] == "h1" for d in res["drift"])


def test_extract_and_render_round_trip_tools():
    samples = _samples()
    page = _article("Round Trip Title", "Zed", "Another body paragraph plenty long.", ["a", "b", "c"])
    rec = extract_record(samples, page)["record"]
    assert rec["h1"] == "Round Trip Title"
    assert render_record(samples, page)["html"] == page


def test_tools_are_registered_on_site_ai_surface():
    names = {t["name"] for t in site_ai_tool_definitions()}
    assert "induce_page_template" in names
    assert "assert_page_against_template" in names


def test_induce_page_codec_returns_artifact_and_digest():
    out = induce_page_codec(_samples())
    assert out["status"] == "ok"
    assert out["codec_html"].startswith('<script type="application/webarchiver+codec">')
    fields = {row["field"] for row in out["region_digest"]}
    assert "h1" in fields                                  # the digest is the LLM's per-hole decision view


def test_assert_codec_eats_the_artifact_for_self_check():
    # the agent's edit→self-check loop: assert a page against an edited codec.html, not re-induced samples
    codec = induce_page_codec(_samples())["codec_html"]
    clean = _article("Fresh New Title", "Zed", "Another body paragraph plenty long.", ["a", "b", "c"])
    assert assert_codec(codec, clean)["status"] == "ok"
    broken = clean.replace("<h1>Fresh New Title</h1>", "<h1></h1>")
    assert assert_codec(codec, broken)["status"] == "extract_incomplete"
