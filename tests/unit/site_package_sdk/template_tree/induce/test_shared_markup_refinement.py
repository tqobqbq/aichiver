from __future__ import annotations

from site_package_sdk.template_tree.codec import to_codec_html
from site_package_sdk.template_tree.extract import assert_extract
from site_package_sdk.template_tree.induce import induce
from site_package_sdk.template_tree.lex import tokenize
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.render import render
from site_package_sdk.template_tree.residual import apply_residual


def _literal_bytes(template: Template) -> int:
    return sum(
        len(part.encode("utf-8", errors="surrogateescape"))
        if isinstance(part, str)
        else sum(_literal_bytes(child) for child in part.subtemplates())
        for part in template.parts
    )


def _assert_byte_exact(template: Template, pages: list[str]) -> None:
    for page in pages:
        result = assert_extract(template, page)
        assert result.status == "ok"
        assert apply_residual(render(template, result.extracted), result.residual) == page


def test_dynamic_canonical_href_is_data_not_alignment_identity() -> None:
    rel_values = (
        "canonical",
        "alternate canonical",
        "CANONICAL   alternate",
        "canonical\nalternate",
    )
    pages = [
        (
            f'<html><head><link rel="{rel_values[index]}" '
            f'href="https://x.test/products/{index}"><title>Product {index}</title>'
            f"</head><body><h1>Product {index}</h1></body></html>"
        )
        for index in range(4)
    ]

    template = induce(pages)[0]
    expected_hrefs = {f"https://x.test/products/{index}" for index in range(4)}
    canonical = next(
        hole
        for hole in template.walk_holes()
        if set(hole.samples) == expected_hrefs
    )

    assert canonical.kind == "var"
    assert canonical.content_kind == "atomic"
    assert all(value not in to_codec_html(template) for value in canonical.samples)
    _assert_byte_exact(template, pages)


def test_singleton_optional_markup_is_frozen_behind_the_lossless_gate() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    values = ('<aside class="promo"><b>Stable offer</b></aside>', " \n", "")
    pages = [f"<main>{value}</main>" for value in values]
    original = Template(parts=[
        "<main>",
        Hole(field="promo", content_kind="rich_html", samples=values, presence=1 / 3),
        "</main>",
    ])

    refined = _maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )
    codec = to_codec_html(refined)

    assert '<aside class="promo"><b>Stable offer</b></aside>' in codec
    assert any(hole.kind == "opt" for hole in refined.walk_holes())
    _assert_byte_exact(refined, pages)


def test_refinement_lifts_same_shape_markup_and_wraps_partial_presence() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    values = (
        '<section class="card"><h2>Alpha</h2><a href="/a">Read A</a></section>',
        '<section class="card"><h2>Beta</h2><a href="/b">Read B</a></section>',
        "",
        '<section class="card"><h2>Gamma</h2><a href="/c">Read C</a></section>',
    )
    pages = [f"<main>{value}</main>" for value in values]
    original = Template(parts=[
        "<main>",
        Hole(
            field="region",
            kind="var",
            content_kind="rich_html",
            samples=values,
            presence=0.75,
        ),
        "</main>",
    ])

    refined = _maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )
    codec = to_codec_html(refined)

    assert _literal_bytes(refined) > _literal_bytes(original)
    assert '<section class="card"><h2>' in codec
    assert "</h2><a href=" in codec
    assert "</a></section>" in codec
    assert any(hole.kind == "opt" for hole in refined.walk_holes())
    assert not any(
        hole.kind == "var" and hole.content_kind == "rich_html"
        for hole in refined.walk_holes()
    )
    _assert_byte_exact(refined, pages)


def test_refinement_lifts_optional_script_shell_without_freezing_payload() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    values = (
        '<script type="application/ld+json">{"name":"Alpha"}</script>',
        "",
        '<script type="application/ld+json">{"name":"Beta"}</script>',
    )
    pages = [f"<head>{value}</head>" for value in values]
    original = Template(parts=[
        "<head>",
        Hole(
            field="metadata",
            kind="var",
            content_kind="rich_html",
            samples=values,
            presence=2 / 3,
        ),
        "</head>",
    ])

    refined = _maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )
    codec = to_codec_html(refined)

    assert '<script type="application/ld+json">' in codec
    assert "</script>" in codec
    assert "Alpha" not in codec
    assert "Beta" not in codec
    assert any(hole.kind == "opt" for hole in refined.walk_holes())
    _assert_byte_exact(refined, pages)


def test_refinement_lifts_common_outer_dom_across_repeated_inner_shapes() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    values = (
        "<section><b>Alpha</b></section>",
        "<section><b>Beta</b></section>",
        "<section><i>Gamma</i></section>",
        "<section><i>Delta</i></section>",
    )
    pages = [f"<main>{value}</main>" for value in values]
    original = Template(parts=[
        "<main>",
        Hole(field="region", content_kind="rich_html", samples=values),
        "</main>",
    ])

    refined = _maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )

    assert _literal_bytes(refined) > _literal_bytes(original)
    assert "<section>" in to_codec_html(refined)
    assert "</section>" in to_codec_html(refined)
    _assert_byte_exact(refined, pages)


def test_adjacent_literals_do_not_hide_later_refinable_siblings() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    left = ("<section><b>A</b></section>", "<section><b>B</b></section>")
    right = ("<aside><i>One</i></aside>", "<aside><i>Two</i></aside>")
    original = Template(parts=[
        "<main>", "<p>a</p>", "<p>b</p>",
        Hole(field="left_region", content_kind="rich_html", samples=left), "<hr>",
        Hole(field="right_region", content_kind="rich_html", samples=right), "</main>",
    ])
    pages = [f"<main><p>a</p><p>b</p>{a}<hr>{b}</main>" for a, b in zip(left, right, strict=True)]

    refined = _maximal_shared_markup_refinement(original, [tokenize(page) for page in pages])

    assert "<section><b>" in to_codec_html(refined)
    assert "<aside><i>" in to_codec_html(refined)
    assert not any(hole.content_kind == "rich_html" for hole in refined.walk_holes())
    _assert_byte_exact(refined, pages)


def test_barren_sample_values_are_built_once_per_refinement_call(monkeypatch) -> None:
    from importlib import import_module

    shared = import_module("site_package_sdk.template_tree.induce.shared_markup")
    barren = ("<b>Unshared</b>", "<i>Different</i>")
    values = ("<section><h2>Alpha</h2></section>", "<section><h2>Beta</h2></section>")
    original = Template(parts=[
        "<main>", Hole(field="barren", content_kind="rich_html", samples=barren),
        "<hr>", Hole(field="region", content_kind="rich_html", samples=values), "</main>",
    ])
    pages = [f"<main>{a}<hr>{b}</main>" for a, b in zip(barren, values, strict=True)]
    build = shared._build_template_within_budget
    hybrid = shared._hybrid_local_template
    calls = 0

    def local_build(token_pages, *args, **kwargs):
        nonlocal calls
        samples = tuple("".join(token.raw for token in page) for page in token_pages)
        if samples == barren:
            calls += 1
            return Template(parts=[Hole(field="unrefined", content_kind="rich_html", samples=samples)])
        return build(token_pages, *args, **kwargs)

    monkeypatch.setattr(shared, "_build_template_within_budget", local_build)
    monkeypatch.setattr(shared, "_hybrid_local_template", lambda samples: None if samples == barren else hybrid(samples))

    refined = shared._maximal_shared_markup_refinement(original, [tokenize(page) for page in pages])

    assert calls == 1
    assert "<section><h2>" in to_codec_html(refined)
    assert any(hole.field == "barren" for hole in refined.walk_holes())
    _assert_byte_exact(refined, pages)


def test_refinement_rejects_a_literal_gain_when_lossless_gate_fails(monkeypatch) -> None:
    from importlib import import_module

    induce_module = import_module(
        "site_package_sdk.template_tree.induce.shared_markup"
    )
    values = (
        "<section><b>Alpha</b></section>",
        "<section><b>Beta</b></section>",
        "<section><b>Gamma</b></section>",
    )
    pages = [f"<main>{value}</main>" for value in values]
    original = Template(parts=[
        "<main>",
        Hole(field="region", content_kind="rich_html", samples=values),
        "</main>",
    ])
    monkeypatch.setattr(induce_module, "_candidate_is_lossless", lambda *_args: False)

    refined = induce_module._maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )

    assert refined is original
    assert to_codec_html(refined) == to_codec_html(original)


def test_nested_refinement_path_replaces_only_the_target_part() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _replace_template_part

    target = Hole(field="target", content_kind="rich_html", samples=("<i>A</i>",) * 3)
    sibling = Hole(field="sibling")
    root = Template(parts=[
        "root-before",
        Hole(
            field="outer",
            kind="opt",
            body=Template(parts=["body-before", target, "body-after", sibling]),
        ),
        "root-after",
    ])

    from site_package_sdk.template_tree.induce.models import _SharedMarkupReplacement

    replaced = _replace_template_part(
        root, (1, 2, 1), _SharedMarkupReplacement(["<i>", Hole(field="leaf"), "</i>"])
    )
    body = next(replaced.holes()).body

    assert body is not None
    assert body.parts[0] == "body-before<i>"
    assert isinstance(body.parts[1], Hole) and body.parts[1].field == "leaf"
    assert body.parts[2] == "</i>body-after"
    assert body.parts[3] == sibling
    assert root.parts[0] == "root-before"
    assert root.parts[2] == "root-after"
    assert next(root.holes()).body.parts[1] is target


def test_refinement_preserves_semantic_rich_holes() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    semantic_holes = [
        Hole(
            field="embedded",
            content_kind="rich_html",
            embedded="json",
            embedded_align={"constant": {}, "data_paths": ["description"]},
            samples=("<p>A</p>", "<p>B</p>"),
        ),
        Hole(
            field="volatile",
            content_kind="rich_html",
            volatile=True,
            samples=("<p>A</p>", "<p>B</p>"),
        ),
        Hole(
            field="opaque",
            content_kind="rich_html",
            opaque=True,
            samples=("<p>A</p>", "<p>B</p>"),
        ),
        Hole(
            field="derived",
            content_kind="rich_html",
            derive=["identity", {"field": "source"}],
            samples=("<p>A</p>", "<p>B</p>"),
        ),
        Hole(
            field="defaulted",
            content_kind="rich_html",
            default=True,
            samples=("<p>A</p>", "<p>B</p>"),
        ),
    ]

    for hole in semantic_holes:
        template = Template(parts=["<main>", hole, "</main>"])
        pages = [f"<main>{sample}</main>" for sample in hole.samples]
        refined = _maximal_shared_markup_refinement(
            template,
            [tokenize(page) for page in pages],
        )
        [preserved] = list(refined.walk_holes())
        assert preserved.field == hole.field
        assert preserved.embedded == hole.embedded
        assert preserved.embedded_align == hole.embedded_align
        assert preserved.volatile == hole.volatile
        assert preserved.opaque == hole.opaque
        assert preserved.derive == hole.derive
        assert preserved.default == hole.default


def test_refinement_updates_structural_decision_fields() -> None:
    from site_package_sdk.template_tree.induce.shared_markup import _maximal_shared_markup_refinement

    values = ("<section><b>A</b></section>", "<section><b>B</b></section>")
    pages = [f"<main>{value}</main>" for value in values]
    original = Template(
        parts=[
            "<main>",
            Hole(field="region", content_kind="rich_html", samples=values),
            "</main>",
        ],
        meta={
            "structural_decisions": [
                {"field": "region", "decision": "review"},
                {"field": "unrelated", "decision": "oneof"},
            ]
        },
    )

    refined = _maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )
    decision_fields = {
        item["field"] for item in refined.meta.get("structural_decisions", [])
    }

    assert "region" not in decision_fields
    assert "unrelated" in decision_fields


def test_refinement_falls_back_when_sparse_local_alignment_exceeds_budget(monkeypatch) -> None:
    from importlib import import_module

    induce_module = import_module(
        "site_package_sdk.template_tree.induce.shared_markup"
    )
    values = ("<section><b>A</b></section>", "<section><b>B</b></section>")
    pages = [f"<main>{value}</main>" for value in values]
    original = Template(parts=[
        "<main>",
        Hole(field="region", content_kind="rich_html", samples=values),
        "</main>",
    ])
    calls = 0

    build_module = import_module("site_package_sdk.template_tree.induce.build")

    def reject_sparse(_left, _right):
        nonlocal calls
        calls += 1
        raise build_module._LcsBudgetExceeded("test")

    monkeypatch.setattr(build_module, "_indexed_lcs", reject_sparse)
    refined = induce_module._maximal_shared_markup_refinement(
        original,
        [tokenize(page) for page in pages],
    )

    assert calls > 0
    assert _literal_bytes(refined) > _literal_bytes(original)
    _assert_byte_exact(refined, pages)
