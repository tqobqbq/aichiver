from webarchiver.site_ai.template_tree.lex import structural_classes, tokenize


def test_byte_faithful_roundtrip():
    for html in [
        '<html><body><h1>Hi</h1><a href="/x" class="btn lg">go</a></body></html>',
        "<div><script>var a=1; if(a<2){b()}</script><style>.x{color:red}</style></div>",
        '<!doctype html><!-- c --><img src=a.png><br/><p data-x="1">t &amp; u</p>',
        "<ul>\n  <li>a</li>\n  <li>b</li>\n</ul>",
    ]:
        assert "".join(t.raw for t in tokenize(html)) == html


def test_attr_and_structural_class_parsing():
    a = tokenize('<a href="/x" class="btn lg-1 Hash9 wayyyy_too_long_token_to_keep_here">go</a>')[0]
    assert a.kind == "open" and a.name == "a"
    assert a.attr_map["href"] == "/x"
    assert ("href", "/x", '"') in a.attrs                  # value + original quote char preserved
    # lowercase css names kept; Title-case enum, digit-hashes, over-long dropped
    assert a.classes == ("btn", "lg-1")


def test_single_quoted_attr_preserves_quote_char():
    a = tokenize("<a title='say \"hi\"' data-n=3>go</a>")[0]
    assert ("title", 'say "hi"', "'") in a.attrs          # single quote remembered (faithful re-serialise)
    assert ("data-n", "3", "") in a.attrs                 # unquoted value → empty quote


def test_valueless_boolean_attr_parses_without_crashing():
    t = tokenize("<button disabled type=submit>Go</button>")[0]
    assert ("disabled", "", "") in t.attrs               # valueless boolean attr (no crash)
    assert ("type", "submit", "") in t.attrs             # unquoted value
    assert "".join(x.raw for x in tokenize("<input required>")) == "<input required>"


def test_rawtext_script_body_is_one_opaque_token():
    kinds = [(t.kind, t.name) for t in tokenize("<script>x < y && z</script>")]
    assert kinds == [("open", "script"), ("rawtext", "script"), ("close", "script")]


def test_pre_body_is_one_rawtext_token():
    html = "<pre>  a < b\n  <span>not markup</span></pre>"
    toks = tokenize(html)

    assert [(t.kind, t.name) for t in toks] == [("open", "pre"), ("rawtext", "pre"), ("close", "pre")]
    assert toks[1].raw == "  a < b\n  <span>not markup</span>"
    assert "".join(t.raw for t in toks) == html


def test_void_and_comment_and_doctype():
    toks = tokenize("<!doctype html><br><img src=a><!-- hi -->t")
    kinds = [t.kind for t in toks]
    assert kinds == ["doctype", "void", "void", "comment", "text"]


def test_key_ignores_varying_attrs_so_tags_align():
    a = tokenize('<a href="/1" class="c">x</a>')[0]
    b = tokenize('<a href="/2" class="c">y</a>')[0]
    assert a.key == b.key  # same skeleton → align; href difference becomes a hole later


def test_structural_classes_helper():
    assert structural_classes("price_color star-rating Three abc123") == ("price_color", "star-rating")
