import random
import gc

import pytest

from webarchiver.site_ai.template_tree import assert_extract, induce
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.tool import scan_codec_relations


def _dp_lcs_len(a, b):
    m, k = len(a), len(b)
    d = [[0] * (k + 1) for _ in range(m + 1)]
    for i in range(m):
        for j in range(k):
            d[i + 1][j + 1] = d[i][j] + 1 if a[i] == b[j] else max(d[i][j + 1], d[i + 1][j])
    return d[m][k]


def test_myers_lcs_matches_reference_and_is_a_valid_alignment():
    from webarchiver.site_ai.template_tree.induce import _lcs

    cases = [
        ([], []), ([1], []), ([], [1]), ([1, 2, 3], [1, 2, 3]),
        ([1, 2, 3, 4], [2, 4, 1, 3]), (list("ABCABBA"), list("CBABAC")),
        ([1, 1, 1], [1, 1]), (list("xaybzc"), list("abc")),
    ]
    for a, b in cases:
        pairs = _lcs(a, b)
        assert all(a[i] == b[j] for i, j in pairs)                      # every pair is a real match
        assert all(pairs[t][0] < pairs[t + 1][0] and pairs[t][1] < pairs[t + 1][1]
                   for t in range(len(pairs) - 1))                      # strictly increasing both axes
        assert len(pairs) == _dp_lcs_len(a, b)                          # maximal (== reference LCS length)


def test_myers_lcs_keeps_deterministic_tie_breaks_with_compact_trace():
    from webarchiver.site_ai.template_tree.induce import _lcs

    assert _lcs(["a", "b"], ["b", "a"]) == [(1, 0)]
    assert _lcs(["a", "b", "a"], ["a", "a"]) == [(0, 0), (2, 1)]
    assert _lcs(["x", "a", "b", "y"], ["a", "z", "b"]) == [(1, 0), (2, 2)]


def test_lcs_uses_exact_linear_memory_fallback_after_trace_budget(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    monkeypatch.setattr(induce_mod, "_MYERS_LCS_TRACE_DISTANCE_LIMIT", 0)
    left = list("ABCABBA") * 8
    right = list("CBABAC") * 8

    pairs = induce_mod._lcs(left, right)

    assert all(left[i] == right[j] for i, j in pairs)
    assert all(
        pairs[index][0] < pairs[index + 1][0]
        and pairs[index][1] < pairs[index + 1][1]
        for index in range(len(pairs) - 1)
    )
    assert len(pairs) == _dp_lcs_len(left, right)


def test_linear_memory_lcs_short_circuits_disjoint_large_streams(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    monkeypatch.setattr(induce_mod, "_MYERS_LCS_TRACE_DISTANCE_LIMIT", 0)

    assert induce_mod._lcs(
        [("left", index) for index in range(2_000)],
        [("right", index) for index in range(2_000)],
    ) == []


def test_induction_gc_guard_restores_the_callers_gc_state() -> None:
    from webarchiver.site_ai.template_tree.induce import _induction_gc_guard

    initially_enabled = gc.isenabled()
    try:
        with _induction_gc_guard():
            assert gc.isenabled() is False
        assert gc.isenabled() is initially_enabled

        gc.disable()
        with _induction_gc_guard():
            assert gc.isenabled() is False
        assert gc.isenabled() is False
    finally:
        if initially_enabled:
            gc.enable()
        else:
            gc.disable()


def test_indexed_lcs_is_exact_for_sparse_and_dense_sequences():
    from webarchiver.site_ai.template_tree.induce import _indexed_lcs

    cases = [
        ([], []), ([1], []), ([], [1]), ([1, 2, 3], [1, 2, 3]),
        ([1, 2, 3, 4], [2, 4, 1, 3]), (list("ABCABBA"), list("CBABAC")),
        ([1, 1, 1], [1, 1]), (list("xaybzc"), list("abc")),
        (["same"] * 80, ["same"] * 60),
    ]
    for left, right in cases:
        pairs = _indexed_lcs(left, right)
        assert all(left[i] == right[j] for i, j in pairs)
        assert all(
            pairs[index][0] < pairs[index + 1][0]
            and pairs[index][1] < pairs[index + 1][1]
            for index in range(len(pairs) - 1)
        )
        assert len(pairs) == _dp_lcs_len(left, right)


def test_indexed_lcs_preserves_myers_alignment_tie_breaks():
    from webarchiver.site_ai.template_tree.induce import _indexed_lcs, _lcs

    rng = random.Random(20260715)
    for _case in range(2_000):
        left = [rng.randrange(5) for _ in range(rng.randrange(18))]
        right = [rng.randrange(5) for _ in range(rng.randrange(18))]
        assert _indexed_lcs(left, right) == _lcs(left, right)


def test_indexed_lcs_bounds_dense_high_distance_alignment(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    monkeypatch.setattr(induce_mod, "_SPARSE_LCS_MYERS_FAST_DISTANCE", 0)
    monkeypatch.setattr(induce_mod, "_SPARSE_LCS_MATCH_DENSITY", 1)
    monkeypatch.setattr(induce_mod, "_SPARSE_LCS_MATCH_LIMIT", 80)
    left = ["a"] * 20 + ["b"] * 20
    right = ["b"] * 20 + ["a"] * 20

    with pytest.raises(induce_mod._LcsBudgetExceeded):
        induce_mod._indexed_lcs(left, right)


def test_default_induction_preserves_legacy_output_after_alignment_budget(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    calls = 0

    def reject_alignment(_left, _right):
        nonlocal calls
        calls += 1
        raise induce_mod._LcsBudgetExceeded("test budget")

    monkeypatch.setattr(induce_mod, "_indexed_lcs", reject_alignment)
    pages = [
        "<html><body><main><h1>Alpha</h1><p>one</p></main></body></html>",
        "<html><body><main><h1>Beta</h1><p>two</p></main></body></html>",
    ]

    templates = induce_mod.induce(pages)
    legacy = induce_mod.induce_legacy(pages)

    assert templates
    assert calls > 0
    assert [to_codec_html(template) for template in templates] == [
        to_codec_html(template) for template in legacy
    ]
    assert all(any(assert_extract(template, page).status == "ok" for template in templates) for page in pages)


def test_iterator_recursive_alignment_budget_preserves_legacy_codec(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    original = induce_mod._indexed_lcs
    recursive_calls = 0

    def reject_item_alignment(left, right):
        nonlocal recursive_calls
        has_iterator = any(
            isinstance(key, tuple) and key and key[0] == "iter"
            for key in (*left, *right)
        )
        if has_iterator:
            return original(left, right)
        recursive_calls += 1
        raise induce_mod._LcsBudgetExceeded("iterator item budget")

    def page(index, count):
        items = "".join(f"<li>Item {index}-{item}</li>" for item in range(count))
        return f"<html><body><main><h1>Page {index}</h1><ul>{items}</ul></main></body></html>"

    pages = [page(0, 2), page(1, 3), page(2, 4)]
    monkeypatch.setattr(induce_mod, "_indexed_lcs", reject_item_alignment)

    default = induce_mod.induce(pages)
    legacy = induce_mod.induce_legacy(pages)

    assert recursive_calls > 0
    assert [to_codec_html(template) for template in default] == [
        to_codec_html(template) for template in legacy
    ]
    assert all(assert_extract(default[0], page_html).status == "ok" for page_html in pages)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("</orphan><br><br>tail", [(1, 1, 2)]),
        ("prefix<i>x</i><i>y</i>", [(1, 3, 2)]),
        ("<a>x</a><b>y</b><a>z</a><b>w</b>", [(0, 6, 2)]),
        ("<a></a></orphan><a></a>", []),
    ],
)
def test_repeat_run_index_matches_balanced_span_semantics(html, expected):
    from webarchiver.site_ai.template_tree.induce import _repeat_runs
    from webarchiver.site_ai.template_tree.lex import tokenize

    runs = _repeat_runs(tokenize(html))

    assert [(run.start, run.width, run.count) for run in runs] == expected


def _article(title, author, date, body, tags):
    lis = "".join(f"<li>{t}</li>" for t in tags)
    return (
        f'<html><body><nav><a href="/">Home</a><a href="/about">About</a></nav>'
        f'<main><h1>{title}</h1><div class="meta"><span class="author">{author}</span><time>{date}</time></div>'
        f'<article><p>{body}</p></article><ul class="tags">{lis}</ul></main>'
        f"<footer>(c) 2026 Example Inc</footer></body></html>"
    )


def _samples(n=6):
    return [
        {
            "url": f"https://x.com/post/{i + 1}",
            "html": _article(
                f"Title {i} unique", f"Author{i}", f"2026-{i + 1:02d}-01",
                f"Body number {i} is sufficiently long and unique content here.",
                [f"t{j}" for j in range(3 + i % 3)],
            ),
        }
        for i in range(n)
    ]


def test_varying_fields_become_holes_chrome_stays_fixed_literal():
    t = induce(_samples())[0]
    fields = {h.field: h for h in t.holes()}
    assert {"h1", "author", "time", "p", "tags_items"} <= set(fields)
    # invariant chrome is FIXED → reproduced verbatim in the template literal
    codec = to_codec_html(t)
    body = codec.split("</script>\n", 1)[1]
    assert '<nav><a href="/">Home</a><a href="/about">About</a></nav>' in body
    assert "<footer>(c) 2026 Example Inc</footer>" in body
    assert "{{" not in body.split("<main>")[0]  # nothing before main is a hole


def test_iterator_with_count_envelope_and_item_hole():
    t = induce(_samples())[0]
    it = t.fields["tags_items"]
    assert it.kind == "iter" and it.item is not None
    assert it.item.fields  # the <li> text is a hole inside the item
    assert it.count[0] >= 1 and it.count[2] >= it.count[0]


def test_iterator_pattern_is_scoped_to_its_parent_region():
    def page(i):
        rows = "".join(f'<li class="item">row {i}-{j}</li>' for j in range(3 + i % 2))
        return (
            '<html><body><main><section class="results"><ul>'
            f'{rows}</ul></section><aside class="summary"><ul>'
            f'<li class="item">summary {i}</li></ul></aside></main></body></html>'
        )

    pages = [page(i) for i in range(6)]
    t = induce(pages)[0]
    iterators = [hole for hole in t.walk_holes() if hole.kind == "iter"]

    assert len(iterators) == 1
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_single_sample_does_not_speculate_iterators():
    html = (
        '<html><head><meta name="description" content="x">'
        '<meta property="og:title" content="x"><meta charset="utf-8"></head>'
        '<body><main><div>one</div><div>two</div><div>three</div></main></body></html>'
    )

    t = induce([html])[0]

    assert not any(hole.kind == "iter" for hole in t.walk_holes())
    assert assert_extract(t, html).status == "ok"


def test_induction_never_returns_an_uncertified_single_candidate(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    monkeypatch.setattr(induce_mod, "_candidate_is_self_consistent", lambda *_args: False)

    with pytest.raises(RuntimeError, match="failed self-consistency for a single sample"):
        induce(["<html><body><main>fixed</main></body></html>"])


def test_induction_self_consistency_gate_does_not_pollute_plan_cache():
    from webarchiver.site_ai.template_tree.plan import clear_plan_cache, plan_cache_info

    clear_plan_cache()
    induce([
        "<html><body><main><h1>First</h1></main></body></html>",
        "<html><body><main><h1>Second</h1></main></body></html>",
    ])

    assert plan_cache_info()["size"] == 0


def test_failed_iterator_candidate_falls_back_to_structured_no_iterator_template(monkeypatch):
    from importlib import import_module

    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    original_gate = induce_mod._candidate_is_self_consistent

    def reject_iterators(template, pages):
        return not any(hole.kind == "iter" for hole in template.walk_holes()) and original_gate(template, pages)

    monkeypatch.setattr(induce_mod, "_candidate_is_self_consistent", reject_iterators)

    def page(i):
        items = "".join(f"<li>item {i}-{j}</li>" for j in range(3 + i % 2))
        return f'<html><body><main><h1>Page {i}</h1><ul>{items}</ul></main></body></html>'

    pages = [page(i) for i in range(4)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert not any(hole.kind == "iter" for hole in templates[0].walk_holes())
    assert any(hole.field == "h1" for hole in templates[0].walk_holes())
    plan = compile_codec_html(to_codec_html(templates[0]), cache=False)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)
    assert all(assert_extract(plan, html).status == "ok" for html in pages)


def _envelope_anchor(label):
    return f"<!-- {label}:{label * 80} -->"


def _envelope_pages(count=3):
    anchors = [_envelope_anchor(label) for label in "ABCD"]
    return [
        anchors[0]
        + f"<section><h1>Title {i}</h1></section>"
        + anchors[1]
        + f"<aside>Summary {i}</aside>"
        + anchors[2]
        + f"<footer>Footer {i}</footer>"
        + anchors[3]
        for i in range(count)
    ]


def test_anchor_envelope_supports_three_pages_and_round_trips():
    from webarchiver.site_ai.template_tree.codec import from_codec_html
    from webarchiver.site_ai.template_tree.induce import _anchor_envelope_template
    from webarchiver.site_ai.template_tree.lex import tokenize
    from webarchiver.site_ai.template_tree.plan import compile_codec_html
    from webarchiver.site_ai.template_tree.render import render
    from webarchiver.site_ai.template_tree.residual import apply_residual

    pages = _envelope_pages()
    template = _anchor_envelope_template([tokenize(html) for html in pages], ["", "", ""])

    assert template is not None and template.sample_count == len(pages)
    assert [hole.field for hole in template.holes()] == ["region_1", "region_2", "region_3"]
    codec = to_codec_html(template)
    reversed_template = _anchor_envelope_template([tokenize(html) for html in reversed(pages)], ["", "", ""])
    assert reversed_template is not None
    assert to_codec_html(reversed_template) == codec
    assert to_codec_html(from_codec_html(codec)) == codec
    plan = compile_codec_html(codec, cache=False)
    for html in pages:
        result = assert_extract(plan, html)
        assert result.status == "ok"
        assert apply_residual(render(plan, result.extracted), result.residual) == html


def test_anchor_envelope_is_used_after_no_iterator_candidate_fails(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    original_gate = induce_mod._candidate_is_self_consistent

    def only_accept_envelope(template, pages):
        fields = {hole.field for hole in template.holes()}
        return bool(fields) and all(field.startswith("region_") for field in fields) and original_gate(template, pages)

    monkeypatch.setattr(induce_mod, "_candidate_is_self_consistent", only_accept_envelope)
    pages = _envelope_pages()

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert len(list(templates[0].holes())) == 3


def test_anchor_envelope_rejects_two_edge_anchors_and_a_giant_gap():
    from webarchiver.site_ai.template_tree.induce import _anchor_envelope_template
    from webarchiver.site_ai.template_tree.lex import tokenize

    left, middle, right = (_envelope_anchor(label) for label in "ABC")
    two_anchor_pages = [left + (char * 1000) + right for char in "xy"]
    giant_gap_pages = [
        left + f"small-{i}" + middle + (char * 4000) + right
        for i, char in enumerate("xy")
    ]

    assert _anchor_envelope_template([tokenize(html) for html in two_anchor_pages], ["", ""]) is None
    assert _anchor_envelope_template([tokenize(html) for html in giant_gap_pages], ["", ""]) is None


def _structural_envelope_page(index, accidental="TRAIN-ONLY"):
    doctype = (
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">'
    )

    def anchor(name):
        return (
            f'<section class="{name}" style="display:block">'
            '<div class="row"><div class="cell"></div></div></section>'
        )

    return (
        doctype
        + f"<html><head><title>Item {index}</title></head><body>"
        + anchor("identity")
        + f"<article>{accidental} identity {index}</article>"
        + anchor("summary")
        + f"<aside>{accidental} summary {index}</aside>"
        + anchor("history")
        + f"<main>{accidental} history {index}</main>"
        + anchor("footer")
        + "</body></html>"
    )


def test_conservative_envelope_does_not_freeze_two_page_coincidences():
    from webarchiver.site_ai.template_tree.induce import _anchor_envelope_templates
    from webarchiver.site_ai.template_tree.lex import tokenize
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    training = [_structural_envelope_page(0), _structural_envelope_page(1)]
    heldout = _structural_envelope_page(2, accidental="HELDOUT")
    _dense, conservative = _anchor_envelope_templates(
        [tokenize(html) for html in training],
        ["", ""],
    )

    assert conservative is not None
    assert not any(
        "TRAIN-ONLY" in part
        for part in conservative.parts
        if isinstance(part, str)
    )
    plan = compile_codec_html(to_codec_html(conservative), cache=False)
    assert all(assert_extract(plan, html).status == "ok" for html in training)
    assert assert_extract(plan, heldout).status == "ok"
    assert assert_extract(plan, heldout.replace("</body>", "</section>")).status == "drift"


def test_public_induce_keeps_one_maximal_candidate_when_a_conservative_alternative_exists(monkeypatch):
    from importlib import import_module

    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    monkeypatch.setattr(induce_mod, "_CONSERVATIVE_HOLE_THRESHOLD", 0)
    training = [_structural_envelope_page(0), _structural_envelope_page(1)]

    forward = induce(training)
    reverse = induce(reversed(training))

    assert len(forward) == 1
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    for template in forward:
        plan = compile_codec_html(to_codec_html(template), cache=False)
        assert all(assert_extract(plan, html).status == "ok" for html in training)


def test_hybrid_candidate_extracts_varying_text_without_freezing_training_labels():
    from webarchiver.site_ai.template_tree.induce import _hybrid_structural_templates
    from webarchiver.site_ai.template_tree.lex import tokenize
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    training = [_structural_envelope_page(0), _structural_envelope_page(1)]
    heldout = _structural_envelope_page(2, accidental="HELDOUT")
    forward = _hybrid_structural_templates([tokenize(html) for html in training], ["", ""])
    reverse = _hybrid_structural_templates([tokenize(html) for html in reversed(training)], ["", ""])

    assert forward
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    candidate = next(
        template
        for template in forward
        if any(hole.content_kind == "atomic" for hole in template.walk_holes())
    )
    plan = compile_codec_html(to_codec_html(candidate), cache=False)
    result = assert_extract(plan, heldout)

    assert result.status == "ok"
    assert any("HELDOUT identity 2" in str(value) for value in result.extracted.values())
    assert all(
        "TRAIN-ONLY" not in part
        for part in candidate.parts
        if isinstance(part, str)
    )


def test_hybrid_keyed_row_candidate_refines_all_direct_text_cells() -> None:
    from webarchiver.site_ai.template_tree.induce import _hybrid_structural_templates
    from webarchiver.site_ai.template_tree.lex import tokenize
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    def page(index: int, *, height: str, weight: str) -> str:
        marker = f"TRAIN-ONLY-{index}"
        table = (
            "<table>"
            f"<tr><th>Listed height</th><td>{height}</td></tr>"
            f"<tr><th>Listed weight</th><td>{weight}</td></tr>"
            f"<tr><th>Pro career</th><td>200{index}-present</td></tr>"
            "</table>"
        )
        return _structural_envelope_page(index, accidental=marker).replace(
            f"<article>{marker} identity {index}</article>",
            f"<article>{marker} identity {index}{table}</article>",
        )

    training = [
        page(1, height="6 ft 8 in", weight="220 lb"),
        page(2, height="6 ft 10 in", weight="240 lb"),
    ]
    heldout = page(3, height="6 ft 9 in", weight="230 lb")
    forward = _hybrid_structural_templates([tokenize(html) for html in training], ["", ""])
    reverse = _hybrid_structural_templates([tokenize(html) for html in reversed(training)], ["", ""])

    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    keyed = [
        template
        for template in forward
        if any(hole.field == "Listed_height" for hole in template.walk_holes())
    ]
    assert len(keyed) == 1
    assert {"Listed_height", "Listed_weight"} <= {
        hole.field for hole in keyed[0].walk_holes()
    }
    plan = compile_codec_html(to_codec_html(keyed[0]), cache=False)
    assert all(assert_extract(plan, html).status == "ok" for html in training)
    result = assert_extract(plan, heldout)
    assert result.status == "ok"
    assert result.extracted["Listed_height"] == "6 ft 9 in"
    assert result.extracted["Listed_weight"] == "230 lb"


def test_hybrid_keyed_row_requires_unique_label_and_direct_text() -> None:
    from webarchiver.site_ai.template_tree.induce import _hybrid_keyed_row_variants

    first = (
        "<table>"
        "<tr><th>Listed height</th><td>6 ft 8 in</td></tr>"
        "</table>"
    )
    second = (
        "<table>"
        "<tr><th>Listed height</th><td>6 ft 10 in</td></tr>"
        "</table>"
    )
    assert set(_hybrid_keyed_row_variants((first, second))) == {"Listed height"}

    double_td_first = first.replace("<th>", '<td class="label">').replace("</th>", "</td>")
    double_td_second = second.replace("<th>", '<td class="label">').replace("</th>", "</td>")
    assert set(_hybrid_keyed_row_variants((double_td_first, double_td_second))) == {
        "Listed height"
    }

    duplicated = first.replace(
        "</table>",
        "<tr><th>Listed height</th><td>6 ft 7 in</td></tr></table>",
    )
    nested_first = first.replace("6 ft 8 in", "<strong>6 ft 8 in</strong>")
    nested_second = second.replace("6 ft 10 in", "<strong>6 ft 10 in</strong>")
    assert "Listed height" not in _hybrid_keyed_row_variants((duplicated, second))
    assert "Listed height" not in _hybrid_keyed_row_variants((nested_first, nested_second))


def test_hybrid_k5_double_td_rows_restore_optional_structure_losslessly() -> None:
    from webarchiver.site_ai.template_tree.induce import (
        _candidate_is_lossless,
        _hybrid_keyed_rows_template,
    )
    from webarchiver.site_ai.template_tree.lex import tokenize

    samples = tuple(
        "<table>"
        f'<tr><td class="label">Name</td><td class="value">Camera {index}</td></tr>'
        + (
            f'<tr><td class="label">Color</td><td class="value">Blue {index}</td></tr>'
            if index % 2 == 0
            else ""
        )
        + f'<tr><td class="label">Price</td><td class="value">${10 + index}</td></tr>'
        "</table>"
        for index in range(5)
    )
    template = _hybrid_keyed_rows_template(samples)

    assert template is not None
    assert _candidate_is_lossless(template, [tokenize(sample) for sample in samples])
    holes = list(template.walk_holes())
    assert {"Name", "Price"} <= {hole.field for hole in holes}
    optional = [hole for hole in holes if hole.kind == "opt"]
    assert len(optional) == 1 and optional[0].presence == 0.6
    assert "Color" in "".join(
        part
        for part in optional[0].body.parts
        if isinstance(part, str)
    )


def test_hybrid_k5_optional_keyed_row_keeps_newline_boundaries_in_context() -> None:
    from webarchiver.site_ai.template_tree.induce import (
        _candidate_is_lossless,
        _hybrid_keyed_rows_template,
    )
    from webarchiver.site_ai.template_tree.lex import tokenize

    samples = tuple(
        '<table>\n<tr><td class="label">Name</td>'
        f'<td class="value">Camera {index}</td></tr>\n'
        + (
            '<tr><td class="label">Color</td>'
            f'<td class="value">Blue {index}</td></tr>\n'
            if index % 2 == 0
            else "\n"
        )
        + '<tr><td class="label">Price</td>'
        f'<td class="value">${10 + index}</td></tr>\n</table>'
        for index in range(5)
    )
    forward = _hybrid_keyed_rows_template(samples)
    reverse = _hybrid_keyed_rows_template(tuple(reversed(samples)))

    assert forward is not None and reverse is not None
    assert to_codec_html(forward) == to_codec_html(reverse)
    assert _candidate_is_lossless(forward, [tokenize(sample) for sample in samples])
    optional = [hole for hole in forward.walk_holes() if hole.kind == "opt"]
    assert len(optional) == 1 and optional[0].presence == 0.6
    assert "Color" in "".join(
        part
        for part in optional[0].body.parts
        if isinstance(part, str)
    )
    assert any(hole.content_kind == "atomic" for hole in optional[0].body.walk_holes())


def test_hybrid_singleton_optional_stays_literal_not_var_or_oneof() -> None:
    from webarchiver.site_ai.template_tree.induce import (
        _Namer,
        _candidate_is_lossless,
        _hybrid_optional_gap,
    )
    from webarchiver.site_ai.template_tree.plan import compile_codec_html
    from webarchiver.site_ai.template_tree.render import render
    from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal
    from webarchiver.site_ai.template_tree.lex import tokenize
    from webarchiver.site_ai.template_tree.model import Template

    singleton = '<aside data-kind="experiment">ONLY-ONCE</aside>'
    samples = (singleton, "", "", "", "")
    optional = _hybrid_optional_gap(samples, _Namer())
    assert optional is not None and optional.kind == "opt" and optional.presence == 0.2
    assert optional.body is not None and optional.body.parts == [singleton]
    assert list(optional.body.walk_holes()) == []

    template = Template(parts=["<main>", optional, "</main>"], sample_count=5)
    pages = [tokenize(f"<main>{sample}</main>") for sample in samples]
    assert _candidate_is_lossless(template, pages)
    assert not any(hole.kind == "oneof" for hole in template.walk_holes())
    assert not any(hole.kind == "var" for hole in optional.body.walk_holes())

    plan = compile_codec_html(to_codec_html(template), cache=False)
    changed = '<main><aside data-kind="experiment">CHANGED</aside></main>'
    result = assert_extract(plan, changed)
    assert result.status == "drift"
    assert result.drift
    assert residual_round_trip_equal(
        render(plan, result.extracted),
        changed,
        result.residual,
        result.masks,
    )


def test_hybrid_contextual_keyed_boundary_spans_rich_gap_and_right_literal() -> None:
    from webarchiver.site_ai.template_tree.induce import (
        _candidate_is_lossless,
        _compose_hybrid_refinement,
        _hybrid_contextual_keyed_replacement,
    )
    from webarchiver.site_ai.template_tree.lex import tokenize
    from webarchiver.site_ai.template_tree.model import Hole, Template

    left = (
        '<table><tr><td class="label">Product Name</td>'
        '<td class="value">'
    )
    right = (
        '</td></tr><tr><td class="label">Product Type</td>'
        '<td class="value">Camera</td></tr></table>'
    )
    gaps = tuple(
        f"Camera {index}"
        + (
            '</td></tr><tr><td class="label">Marketing Information</td>'
            f'<td class="value">Pitch {index}'
            if index % 2 == 0
            else ""
        )
        for index in range(5)
    )

    def refine(samples: tuple[str, ...]) -> Template:
        template = Template(parts=[
            left,
            Hole(field="region", content_kind="rich_html", samples=samples),
            right,
        ], sample_count=len(samples))
        replacement = _hybrid_contextual_keyed_replacement(template, 1)
        assert replacement is not None and replacement.end == 3
        return _compose_hybrid_refinement(template, {1: replacement}, {1})

    forward = refine(gaps)
    reverse = refine(tuple(reversed(gaps)))
    pages = [tokenize(left + gap + right) for gap in gaps]

    assert to_codec_html(forward) == to_codec_html(reverse)
    assert _candidate_is_lossless(forward, pages)
    assert any(hole.field == "Product_Name" for hole in forward.walk_holes())
    optional = [hole for hole in forward.walk_holes() if hole.kind == "opt"]
    assert len(optional) == 1 and optional[0].presence == 0.6


def test_hybrid_k5_dense_refinement_is_order_invariant() -> None:
    from webarchiver.site_ai.template_tree.induce import _hybrid_structural_templates
    from webarchiver.site_ai.template_tree.lex import tokenize

    pages = [
        _structural_envelope_page(index, accidental=f"VALUE-{index}").replace(
            f"<article>VALUE-{index} identity {index}</article>",
            "<article>"
            f'<table><tr><td class="label">Name</td><td>Camera {index}</td></tr>'
            + (
                f'<tr><td class="label">Color</td><td>Blue {index}</td></tr>'
                if index % 2 == 0
                else ""
            )
            + f'<tr><td class="label">Price</td><td>${10 + index}</td></tr></table>'
            "</article>",
        )
        for index in range(5)
    ]
    forward = _hybrid_structural_templates([tokenize(page) for page in pages], [""] * 5)
    reverse = _hybrid_structural_templates([tokenize(page) for page in reversed(pages)], [""] * 5)

    assert forward
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    assert any(hole.kind == "opt" for hole in forward[0].walk_holes())
    assert any(hole.content_kind == "atomic" for hole in forward[0].walk_holes())


def test_attribute_value_variation_is_a_hole():
    def page(i):
        return f'<html><body><main><a class="buy" href="/p/{i}">Buy {i}</a></main></body></html>'
    t = induce([{"html": page(i)} for i in range(5)])[0]
    codec = to_codec_html(t)
    assert 'href="{{buy_href}}"' in codec  # href varies → attr hole; class constant
    assert 'class="buy"' in codec


def test_dynamic_attribute_tail_is_separate_from_following_markup_anchor():
    pages = [
        f'<base href="https://example.test/item/{i}"/>\n<!doctype html>'
        f'<html><body><main><h1>Item {i}</h1></main></body></html>'
        for i in range(4)
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_dynamic_tag_reconstruction_preserves_source_name_casing():
    pages = [
        f'<html><head><META name="description" content="item {i}"></head>'
        f'<body><main><h1>Item {i}</h1></main></body></html>'
        for i in range(4)
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert "<META" in to_codec_html(templates[0])
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_dynamic_attribute_reconstruction_preserves_source_name_casing():
    pages = [
        f'<html><body><main><a onMouseOver="show({i})" onMouseOut="hide({i})">Item</a>'
        '</main></body></html>'
        for i in range(4)
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    codec = to_codec_html(templates[0])
    assert "onMouseOver" in codec and "onMouseOut" in codec
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_exact_equal_relation_is_scanned_and_induction_collapses_the_later_leaf():
    import copy

    def page(i):
        return (
            f'<html><body><main><span class="price">${10 + i}.00</span>'
            f'<span class="mirror">${10 + i}.00</span></main></body></html>'
        )

    samples = [{"html": page(i)} for i in range(6)]
    t = induce(samples)[0]
    assert {"price", "mirror"} <= set(t.fields)
    assert t.fields["price"].stored
    assert t.fields["mirror"].derive == ["identity", {"field": "price"}]
    assert "record_asserts" not in t.meta and "derives" not in t.meta

    uncollapsed = copy.deepcopy(t)
    uncollapsed.fields["mirror"].derive = None
    scan = scan_codec_relations(to_codec_html(uncollapsed), samples)
    assert {"assert": "equal", "fields": ["mirror", "price"], "verified_on": 6} in scan["equal_pairs"]

    bad = assert_extract(t, page(3).replace('<span class="mirror">$13.00</span>', '<span class="mirror">$99.00</span>'))
    assert bad.status == "drift"
    assert any(d.kind == "derive" and d.reason == "derive_mismatch" for d in bad.drift)


def test_slug_derive_is_scanned_not_proposed_and_llm_authors_the_annotation():
    def page(i):
        return (
            f"<html><body><main><h1>Product {i} Deluxe</h1>"
            f'<span class="slug">product-{i}-deluxe</span></main></body></html>'
        )

    samples = [{"html": page(i)} for i in range(6)]
    t = induce(samples)[0]
    slug = t.fields["slug"]
    assert slug.derive is None and "derives" not in t.meta              # U11: no auto-derive
    scan = scan_codec_relations(to_codec_html(t), samples)
    assert {"field": "slug", "fn": ["slugify", {"field": "h1"}], "fields": ["h1"], "verified_on": 6} in scan["derive_candidates"]

    slug.derive = ["slugify", {"field": "h1"}]                          # the LLM's call
    t.meta["derives"] = {"slug": {"fn": slug.derive, "match": "exact", "on_fail": "hard_fail"}}
    ok = assert_extract(t, page(7))
    assert ok.status == "ok"
    assert ok.extracted == {"h1": "Product 7 Deluxe"}                   # derived value asserted, not stored

    bad = assert_extract(t, page(7).replace("product-7-deluxe", "wrong-slug"))
    assert bad.status == "drift"
    assert any(d.kind == "derive" for d in bad.drift)


def test_optional_block_present_in_some_pages():
    def page(i, promo):
        p = '<aside class="promo"><p>Sale!</p></aside>' if promo else ""
        return f'<html><body><main><div class="product"><h1>Item {i}</h1>{p}</div></main></body></html>'
    t = induce([{"html": page(i, i % 2 == 0)} for i in range(6)])[0]
    codec = to_codec_html(t)
    assert "{{#if" in codec and "promo" in codec


def test_optional_whitespace_is_not_emitted_as_an_unanchored_block():
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    pages = [
        "<html><body><main><h1>A</h1>\n\t<footer>F</footer></main></body></html>",
        "<html><body><main><h1>B</h1><footer>F</footer></main></body></html>",
    ]
    t = induce(pages)[0]

    compile_codec_html(to_codec_html(t))
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_all_whitespace_text_variation_does_not_create_a_record_hole():
    pages = [
        "<html><body><main><div> \n </div></main></body></html>",
        "<html><body><main><div>\t</div></main></body></html>",
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert not list(templates[0].holes())


def test_mixed_empty_and_nonempty_text_is_not_silently_pruned():
    pages = [
        "<html><body><main><div> </div></main></body></html>",
        "<html><body><main><div>meaningful</div></main></body></html>",
    ]

    templates = induce(pages)
    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    template = templates[0]
    field = next(hole for hole in template.walk_holes() if hole.samples == ("", "meaningful"))

    assert field.presence == 0.5
    assert all(assert_extract(template, html).status == "ok" for html in pages)


def test_script_is_kept_not_dropped_and_embedded_is_rich():
    def page(i):
        return (f'<html><body><main><h1>P{i}</h1></main>'
                f'<script type="application/ld+json">{{"sku":"S{i}"}}</script></body></html>')
    t = induce([{"html": page(i)} for i in range(4)])[0]
    codec = to_codec_html(t)
    assert "<script" in codec                # not dropped (no _DROP_TAGS)
    assert "{{{" in codec                    # embedded JSON rendered raw (rich_html)


def test_low_confidence_for_single_sample():
    t = induce(_samples(1))[0]
    assert t.confidence < 0.6                     # one sample is never shippable
    assert not any(h.kind == "var" for h in t.holes())  # no cross-page text variation yet


def test_high_confidence_for_clean_repeated_template():
    assert induce(_samples(8))[0].confidence >= 0.9


def test_public_induce_unifies_two_page_types_as_oneof_forms():
    def listing(i):
        rows = "".join(f'<div class="row"><a href="/p/{r}">item {r}</a></div>' for r in range(i, i + 5))
        return f'<html><body><nav><a href="/">H</a></nav><section class="results">{rows}</section></body></html>'

    samples = _samples(4) + [{"url": f"https://x.com/list/{i}", "html": listing(i)} for i in range(4)]
    trees = induce(samples)
    assert len(trees) == 1
    template = trees[0]
    assert template.sample_count == 8
    oneofs = [hole for hole in template.walk_holes() if hole.kind == "oneof"]
    assert len(oneofs) == 1
    assert {arm.sample_count for _name, arm in oneofs[0].arms or ()} == {4}
    assert all(assert_extract(template, sample["html"]).status == "ok" for sample in samples)


def test_clustering_is_independent_of_input_order(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")

    signatures = {
        "a": frozenset(range(1, 11)),
        "b": frozenset((*range(1, 10), 11)),
        "c": frozenset((*range(1, 9), 11, 12)),
    }
    monkeypatch.setattr(induce_mod, "_signature", lambda page: signatures[page[0]])

    def memberships(order):
        pages = [[name] for name in order]
        return {
            frozenset(order[index] for index in members)
            for members in induce_mod._cluster(pages)
        }

    assert memberships(["a", "b", "c"]) == memberships(["b", "a", "c"])


def test_clustering_keeps_a_similar_bridge_in_the_largest_template(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("webarchiver.site_ai.template_tree.induce")
    signatures = {
        "left": frozenset(range(10)),
        "bridge": frozenset((*range(9), 10)),
        "right": frozenset((*range(8), 10, 11)),
    }
    monkeypatch.setattr(induce_mod, "_signature", lambda page: signatures[page[0]])

    clusters = induce_mod._cluster([[name] for name in ("left", "bridge", "right")])

    assert clusters == [[0, 1, 2]]


def test_attribute_present_on_some_pages_is_not_dropped():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        extra = f' data-id="{i}"' if i else ""        # absent on page 0, present on 1..5
        return f'<html><body><main><div class="card"{extra}><h1>Item {i}</h1></div></main></body></html>'
    templates = induce([{"html": page(i)} for i in range(6)])
    assert len(templates) == 1 and templates[0].sample_count == 6
    t = templates[0]
    rec = extract(t, page(3))
    assert rec["h1"] == "Item 3"                       # neighbour still extracts (no frozen-page-0 anchor)
    assert "{{" in to_codec_html(t).split("</script>\n", 1)[1]   # differing attr region became a hole, not dropped


def test_optional_attribute_is_not_a_required_empty_slot():
    def page(i):
        extra = f' data-id="{i}"' if i else ""
        return f'<html><body><main><div{extra}><h1>Item {i}</h1></div></main></body></html>'

    pages = [page(i) for i in range(6)]
    templates = induce(pages)
    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    t = templates[0]

    assert "{{#if" in to_codec_html(t)
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_provisional_field_names_are_codec_safe():
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    pages = [
        f'<html><body><main><fb:like href="/post/{i}">Like {i}</fb:like></main></body></html>'
        for i in range(4)
    ]
    t = induce(pages)[0]

    assert all(":" not in hole.field for hole in t.walk_holes())
    compile_codec_html(to_codec_html(t))


def test_attribute_order_does_not_split_the_candidate():
    def page(i):
        attrs = f'class="buy" href="/p/{i}"' if i % 2 else f'href="/p/{i}" class="buy"'
        return f'<html><body><main><a {attrs}>Buy {i}</a></main></body></html>'

    pages = [page(i) for i in range(6)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_table_text_alignment_respects_cell_ordinal():
    def page(i):
        return (
            '<html><body><main><table><tr>'
            f'<td>Name {i}</td><td>{10 + i}</td><td>{20 + i}</td>'
            '</tr></table></main></body></html>'
        )

    pages = [page(i) for i in range(4)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_mixed_empty_attribute_value_is_retained_as_optional_field():
    pages = [
        '<html><body><main><a title="">Item</a></main></body></html>',
        '<html><body><main><a title="Meaningful">Item</a></main></body></html>',
    ]
    templates = induce(pages)
    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    template = templates[0]
    field = next(hole for hole in template.walk_holes() if hole.samples == ("", "Meaningful"))

    assert field.presence == 0.5
    assert all(assert_extract(template, html).status == "ok" for html in pages)


def test_induction_order_is_stable_when_pages_share_prefix_length_and_signature():
    prefix = '<html><body><main><p>' + ("x" * 300) + "</p><h1>"
    pages = [prefix + value + "</h1></main></body></html>" for value in ("cc", "aa", "bb")]

    forward = [to_codec_html(template) for template in induce(pages)]
    reverse = [to_codec_html(template) for template in induce(reversed(pages))]

    assert forward == reverse


def test_varying_comment_becomes_hole_not_frozen_literal():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        return f"<html><body><!-- build {i}000 --><main><h1>Item {i}</h1></main></body></html>"
    t = induce([{"html": page(i)} for i in range(6)])[0]
    assert "build 0000" not in to_codec_html(t)        # not frozen to page-0 bytes
    assert extract(t, page(3))["h1"] == "Item 3"       # varying comment no longer poisons the next anchor


def test_varying_doctype_becomes_hole_not_frozen_literal():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        return f"<!doctype html build-{i}><html><body><main><h1>Item {i}</h1></main></body></html>"

    t = induce([{"html": page(i)} for i in range(6)])[0]

    assert "build-0" not in to_codec_html(t)
    assert extract(t, page(4))["h1"] == "Item 4"


def test_variable_short_list_is_iterator_even_below_three():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        items = "".join(f'<li class="t">x{r}</li>' for r in range(1 + i % 2))   # 1 or 2 items per page
        return f'<html><body><main><ul class="tags">{items}</ul></main></body></html>'
    t = induce([{"html": page(i)} for i in range(6)])[0]
    it = next((h for h in t.walk_holes() if h.kind == "iter"), None)
    assert it is not None                              # 1↔2 varying count ⇒ iterator, not a None-extracting opt
    assert len(extract(t, page(1))[it.field]) == 2


def test_constant_sibling_pair_stays_fixed_not_an_iterator():
    # two nav links, always exactly two → fixed structure, NOT an iterator (count never varies)
    t = induce(_samples())[0]
    assert '<nav><a href="/">Home</a><a href="/about">About</a></nav>' in to_codec_html(t)


def test_valueless_attr_survives_induction_verbatim():
    def page(i):
        return f"<html><body><main><button disabled>Buy {i}</button></main></body></html>"
    t = induce([{"html": page(i)} for i in range(4)])[0]
    assert "<button disabled>" in to_codec_html(t)     # constant valueless attr kept, no crash, no quotes added


def test_mixed_quote_varying_attr_does_not_swallow_the_page():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        q = '"' if i % 2 == 0 else "'"
        return f"<html><body><main><a class=\"buy\" href={q}/p/{i}{q}>Buy</a></main></body></html>"
    t = induce([{"html": page(i)} for i in range(6)])[0]
    # href quote alternates across pages → coarse attrs hole; extraction must still bound the value
    for i in (0, 1):
        attrs_val = next(v for k, v in extract(t, page(i)).items() if k.endswith("_attrs"))
        assert f"/p/{i}" in attrs_val and "<" not in attrs_val   # captured the attr region, not the whole page


def test_void_tag_varying_attr_keeps_source_closing():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        return f'<html><body><main><img src="/img/{i}.png"><h1>Item {i}</h1></main></body></html>'
    t = induce([{"html": page(i)} for i in range(5)])[0]
    assert 'src="{{img_src}}">' in to_codec_html(t)    # void <img> keeps '>' (not turned into '/>')
    assert extract(t, page(2))["img_src"] == "/img/2.png"


def test_iterator_void_closing_variants_use_a_common_anchor():
    def page(i):
        endings = (" />", ">", " >")
        images = "".join(
            f'<img class="thumb" src="/img/{i}-{j}.png"{endings[j]}'
            for j in range(3)
        )
        return f'<html><body><main><div class="gallery">{images}</div></main></body></html>'

    pages = [page(i) for i in range(4)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_alternate_link_targets_generalize_beyond_induction_entities():
    def page(entity_id):
        target = f"https://example.test/items/{entity_id}"
        encoded = f"https%3A%2F%2Fexample.test%2Fitems%2F{entity_id}"
        return (
            '<!DOCTYPE html><html><head>'
            f'<link rel="alternate" hrefLang="ja" href="{target}"/>'
            '<link rel="alternate" type="application/json+oembed" '
            f'href="https://embed.test/oembed?url={encoded}"/>'
            f'</head><body><h1>Item {entity_id}</h1></body></html>'
        )

    template = induce(
        [
            {"html": page(101), "url": "https://example.test/items/101"},
            {"html": page(202), "url": "https://example.test/items/202"},
        ]
    )[0]
    codec = to_codec_html(template)

    assert "items/101" not in codec
    assert "items/202" not in codec
    assert assert_extract(template, page(303)).status == "ok"


def test_robots_policy_is_optional_in_dom_and_ignored_in_embedded_state():
    def page(entity_id, *, robots):
        robots_meta = (
            '<meta name="robots" content="max-image-preview:large"/>'
            if robots
            else ""
        )
        embedded_robots = ',"meta":{"robots":"max-image-preview:large"}' if robots else ""
        return (
            f'<html><head>{robots_meta}'
            '<script id="__NEXT_DATA__" type="application/json">'
            f'{{"props":{{"title":"Item {entity_id}"{embedded_robots}}}}}'
            '</script></head>'
            f'<body><h1>Item {entity_id}</h1></body></html>'
        )

    template = induce([page(1, robots=True), page(2, robots=True)])[0]
    codec = to_codec_html(template)

    assert "{{#if robots_meta_opt}}" in codec
    assert assert_extract(template, page(3, robots=False)).status == "ok"


def test_fingerprinted_deployment_assets_and_build_ids_do_not_freeze_codec():
    def page(entity_id, fingerprint):
        return (
            '<html><head>'
            '<link rel="stylesheet" '
            f'href="https://cdn.example.test/_next/static/css/main-{fingerprint}.css"/>'
            f'<script src="https://cdn.example.test/_next/static/{fingerprint}/app.js"></script>'
            '<script id="__NEXT_DATA__" type="application/json">'
            f'{{"buildId":"{fingerprint}","props":{{"title":"Item {entity_id}"}}}}'
            '</script></head>'
            f'<body><h1>Item {entity_id}</h1></body></html>'
        )

    original = "0123456789abcdef"
    replacement = "fedcba9876543210"
    template = induce([page(1, original), page(2, original)])[0]
    codec = to_codec_html(template)

    assert original not in codec
    assert "@volatile:link_href_asset" in codec
    assert "@volatile:script_src_asset" in codec
    assert assert_extract(template, page(3, replacement)).status == "ok"
