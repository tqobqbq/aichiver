from __future__ import annotations

from aichiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from aichiver.site_ai.template_tree.extract import assert_extract
from aichiver.site_ai.template_tree.induce import induce
from aichiver.site_ai.template_tree.render import render
from aichiver.site_ai.template_tree.residual import residual_round_trip_equal


def _round_trips(template, page: str) -> None:
    result = assert_extract(template, page)
    assert result.status == "ok" and not result.drift
    assert residual_round_trip_equal(
        render(template, result.extracted),
        page,
        result.residual,
        result.masks,
    )


def test_field_and_attribute_values_never_create_oneof_arms() -> None:
    pages = [
        (
            '<html><body><article class="card" data-id="%s">'
            '<h1>Title %s</h1><p>Body %s</p></article></body></html>'
        )
        % (index, index, index)
        for index in range(4)
    ]

    [template] = induce(pages)

    assert not any(hole.kind == "oneof" for hole in template.walk_holes())
    assert {hole.kind for hole in template.walk_holes()} == {"var"}
    assert template.meta.get("structural_decisions") in (None, [])
    for page in pages:
        _round_trips(template, page)


def test_unproven_dom_alternatives_fall_back_to_var_with_compact_review_hint() -> None:
    prefix = '<html><body><header>Shared</header><main>'
    suffix = '</main><footer>Shared</footer></body></html>'
    bodies = (
        '<article><h1>Article 1</h1></article>',
        '<article><h1>Article 2</h1></article>',
        '<table><tbody><tr><td>Only table</td></tr></tbody></table>',
        '<video controls src="only-video.mp4"></video>',
    )
    pages = [prefix + body + suffix for body in bodies]

    [template] = induce(pages)

    assert not any(hole.kind == "oneof" for hole in template.walk_holes())
    rich = [
        hole
        for hole in template.walk_holes()
        if hole.kind == "var" and hole.content_kind == "rich_html"
    ]
    assert len(rich) == 1
    [decision] = template.meta["structural_decisions"]
    assert decision == {
        "field": rich[0].field,
        "decision": "review",
        "fallback": "var",
        "reason": "insufficient_repeated_dom_evidence",
        "variants": decision["variants"],
        "prompt": "DOM differs; keep var unless these are stable repeated forms.",
    }
    assert sorted(variant["samples"] for variant in decision["variants"]) == [1, 1, 2]
    assert all(
        set(variant) == {"samples", "dom", "token_count"}
        for variant in decision["variants"]
    )
    codec = to_codec_html(template)
    assert to_codec_html(from_codec_html(codec)) == codec
    for page in pages:
        _round_trips(template, page)


def test_existing_form_names_stay_stable_when_a_third_dom_form_is_added() -> None:
    prefix = "<html><body><main>"
    suffix = "</main></body></html>"
    articles = [prefix + f"<article><h1>A{index}</h1></article>" + suffix for index in range(2)]
    tables = [
        prefix + f"<table><tbody><tr><td>T{index}</td></tr></tbody></table>" + suffix
        for index in range(2)
    ]
    videos = [prefix + f'<video src="v{index}.mp4"></video>' + suffix for index in range(2)]

    [two_form] = induce([*articles, *tables])
    [three_form] = induce([*videos, *tables, *articles])
    [two_choice] = [hole for hole in two_form.holes() if hole.kind == "oneof"]
    [three_choice] = [hole for hole in three_form.holes() if hole.kind == "oneof"]

    two_names = {name for name, _arm in two_choice.arms or ()}
    three_names = {name for name, _arm in three_choice.arms or ()}
    assert len(two_names) == 2
    assert len(three_names) == 3
    assert two_names < three_names
