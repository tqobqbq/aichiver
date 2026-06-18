from webarchiver.site_ai.template_tree.canon import canonicalize


def test_offmap_recovers_original_bytes():
    html = '<ul>\n  <li class="t">  hello  world  </li>\n</ul>'
    c = canonicalize(html)
    # every canonical index maps back to a real byte offset; the sentinel closes the range
    assert len(c.offmap) == len(c.text) + 1 and c.offmap[-1] == len(html)
    # a slice taken on the canonical form recovers the *original* bytes between those points
    i = c.text.index("hello")
    j = c.text.index("</li>")
    assert c.raw(i, j) == "hello  world  "          # original spacing preserved in the value


def test_indentation_between_tags_is_folded_away():
    compact = '<ul><li class="t">a</li><li class="t">b</li></ul>'
    pretty = '<ul>\n  <li class="t">a</li>\n  <li class="t">b</li>\n</ul>'
    assert canonicalize(compact).text == canonicalize(pretty).text


def test_internal_text_whitespace_collapses_to_single_space():
    assert canonicalize("<p>a   b\t\nc</p>").text == "<p>a b c</p>"


def test_rawtext_and_pre_keep_bytes_verbatim():
    js = "<script>var a = 1 ;\n  if (a<2) {}</script>"
    assert canonicalize(js).text == js                # script body folds nothing
    pre = "<pre>  line1\n    line2  </pre>"
    assert canonicalize(pre).text == pre              # <pre> whitespace is significant


def test_tag_bytes_are_verbatim_attribute_values_not_folded():
    html = '<a title="two  spaces" href="/x">go</a>'
    assert 'title="two  spaces"' in canonicalize(html).text   # whitespace inside an attr value kept
