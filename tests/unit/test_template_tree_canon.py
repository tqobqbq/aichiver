from webarchiver.site_ai.template_tree.canon import canon_literal, canonicalize


def test_offmap_recovers_original_bytes():
    html = '<ul>\n  <li class="t">  hello  world  </li>\n</ul>'
    c = canonicalize(html)
    assert not hasattr(c, "text")
    assert not hasattr(c, "offmap")
    assert len(c.runs) < len(html)          # runs, not a per-character offmap
    assert c.raw_offset(len(c)) == len(html)
    # a slice taken on the canonical form recovers the *original* bytes between those points
    i = c.find("hello")
    j = c.find("</li>")
    assert c.raw(i, j) == "hello  world  "          # original spacing preserved in the value


def test_indentation_between_tags_is_folded_away():
    compact = '<ul><li class="t">a</li><li class="t">b</li></ul>'
    pretty = '<ul>\n  <li class="t">a</li>\n  <li class="t">b</li>\n</ul>'
    assert canonicalize(compact).to_text() == canonicalize(pretty).to_text()


def test_partial_tag_tail_literal_uses_complete_page_intertag_whitespace_semantics():
    literal = '"/>\n<!doctype html><html>'
    page = '<base href="https://example.test/item/1"/>\n<!doctype html><html>'
    live = canonicalize(page).to_text()

    assert canon_literal(literal) == '"/> <!doctype html><html>'
    contextual = canon_literal(literal, partial_tag_tail=True)
    assert contextual == '"/><!doctype html><html>'
    assert live.endswith(contextual)


def test_quote_led_text_literal_is_not_assumed_to_be_an_attribute_tail():
    literal = '" >\n<span>fixed</span></p>'

    assert canon_literal(literal) == '" > <span>fixed</span></p>'


def test_internal_text_whitespace_collapses_to_single_space():
    assert canonicalize("<p>a   b\t\nc</p>").to_text() == "<p>a b c</p>"


def test_rawtext_and_pre_keep_bytes_verbatim():
    js = "<script>var a = 1 ;\n  if (a<2) {}</script>"
    assert canonicalize(js).to_text() == js                # script body folds nothing
    pre = "<pre>  line1\n    line2  </pre>"
    assert canonicalize(pre).to_text() == pre              # <pre> whitespace is significant


def test_depth_index_records_depth_offsets_and_matching_close():
    html = '<main><div class="ad"><p>x</p><span>y</span></div><footer>z</footer></main>'
    c = canonicalize(html)
    div = next(tok for tok in c.depth.tokens if tok.kind == "open" and tok.name == "div")
    p = next(tok for tok in c.depth.tokens if tok.kind == "open" and tok.name == "p")
    span = next(tok for tok in c.depth.tokens if tok.kind == "open" and tok.name == "span")

    assert div.depth == 1
    assert p.depth == 2
    assert span.depth == 2
    assert c.html[div.raw_start:div.raw_end] == '<div class="ad">'
    assert c.raw_offset(div.canon_end) == div.raw_end
    assert div.matching_close_start is not None
    assert c.raw(div.matching_close_start, div.matching_close_end) == "</div>"
    assert c.depth.close_start_after(div.canon_end) == div.matching_close_start
    assert c.depth.close_end_after(div.canon_end) == div.matching_close_end


def test_tag_bytes_are_verbatim_attribute_values_not_folded():
    html = '<a title="two  spaces" href="/x">go</a>'
    assert canonicalize(html).find('title="two  spaces"') != -1   # whitespace inside an attr value kept


def test_plan_hot_path_does_not_materialize_canonical_text(monkeypatch):
    from webarchiver.site_ai.template_tree.codec import to_codec_html
    from webarchiver.site_ai.template_tree.extract import assert_extract
    from webarchiver.site_ai.template_tree.model import Hole, Template
    from webarchiver.site_ai.template_tree.plan import compile_codec_html
    from webarchiver.site_ai.template_tree.canon import Canon

    template = Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])
    plan = compile_codec_html(to_codec_html(template))       # literal canonicalization happens at compile time only

    def fail_to_text(self):
        raise AssertionError("hot path must search runs, not materialize canonical text")

    monkeypatch.setattr(Canon, "to_text", fail_to_text)
    result = assert_extract(plan, "<main>\n  <h1>Hello</h1>\n</main>")

    assert result.status == "ok"
    assert result.extracted == {"title": "Hello"}
