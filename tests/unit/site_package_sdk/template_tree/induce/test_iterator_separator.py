from __future__ import annotations

import pytest

from site_package_sdk.template_tree.codec import from_codec_html, to_codec_html
from site_package_sdk.template_tree.extract import assert_extract
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.plan import compile_codec_html
from site_package_sdk.template_tree.render import render
from site_package_sdk.template_tree.residual import apply_residual


def _separated_template(*, dynamic_separator: bool = False) -> Template:
    separator = Template(parts=[
        '<li class="separator">',
        Hole(field="separator_text") if dynamic_separator else "•",
        "</li>",
    ])
    return Template(parts=[
        '<ul class="items">',
        Hole(
            field="items",
            kind="iter",
            item=Template(parts=['<li class="item">', Hole(field="label"), "</li>"]),
            separator=separator,
            count=(1, 2, 4),
        ),
        "</ul>",
    ])


def test_legacy_iterator_codec_without_separator_is_unchanged() -> None:
    template = Template(parts=[
        "<ul>",
        Hole(
            field="items",
            kind="iter",
            item=Template(parts=["<li>", Hole(field="value"), "</li>"]),
        ),
        "</ul>",
    ])

    codec = to_codec_html(template)
    body = codec.split("</script>\n", 1)[1]
    reparsed = from_codec_html(codec)

    assert body == "<ul>{{#each items}}<li>{{value}}</li>{{/each}}</ul>"
    assert "#separator" not in codec
    assert reparsed.fields["items"].separator is None
    assert to_codec_html(reparsed) == codec


def test_separator_codec_syntax_is_readable_and_a_fixed_point() -> None:
    codec = to_codec_html(_separated_template())
    body = codec.split("</script>\n", 1)[1]
    reparsed = from_codec_html(codec)

    assert body == (
        '<ul class="items">{{#each items}}'
        '<li class="item" data-wa--min-count="1">{{label}}</li>'
        '{{#separator}}<li class="separator">•</li>{{/separator}}'
        "{{/each}}</ul>"
    )
    assert reparsed.fields["items"].separator is not None
    assert reparsed.fields["items"].separator.parts == ['<li class="separator">•</li>']
    assert to_codec_html(reparsed) == codec
    compile_codec_html(codec, cache=False)


def test_separator_render_extract_and_round_trip_follow_item_separator_item() -> None:
    template = _separated_template()
    plan = compile_codec_html(to_codec_html(template), cache=False)
    record = {"items": [{"label": "Alpha"}, {"label": "Beta"}, {"label": "Gamma"}]}
    page = (
        '<ul class="items"><li class="item">Alpha</li>'
        '<li class="separator">•</li><li class="item">Beta</li>'
        '<li class="separator">•</li><li class="item">Gamma</li></ul>'
    )

    assert render(template, record) == page
    assert render(plan, record) == page
    assert render(plan, {"items": [{"label": "Only"}]}) == (
        '<ul class="items"><li class="item">Only</li></ul>'
    )
    assert render(plan, {"items": []}) == '<ul class="items"></ul>'

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == record
    assert apply_residual(render(plan, result.extracted), result.residual) == page


def test_separator_fields_are_asserted_but_not_added_to_the_record() -> None:
    plan = compile_codec_html(to_codec_html(_separated_template(dynamic_separator=True)), cache=False)
    page = (
        '<ul class="items"><li class="item">Alpha</li>'
        '<li class="separator">live glyph</li><li class="item">Beta</li></ul>'
    )

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {"items": [{"label": "Alpha"}, {"label": "Beta"}]}
    rendered = render(plan, result.extracted)
    assert rendered == (
        '<ul class="items"><li class="item">Alpha</li>'
        '<li class="separator"></li><li class="item">Beta</li></ul>'
    )
    assert apply_residual(rendered, result.residual) == page


def test_missing_separator_between_items_is_iterator_drift() -> None:
    plan = compile_codec_html(to_codec_html(_separated_template()), cache=False)
    page = (
        '<ul class="items"><li class="item">Alpha</li>'
        '<li class="item">Beta</li></ul>'
    )

    result = assert_extract(plan, page)

    assert result.status == "drift"
    assert any(item.kind == "iterator" and item.reason == "separator_missing" for item in result.drift)
    assert result.extracted == {"items": [{"label": "Alpha"}, {"label": "Beta"}]}


def test_separator_without_following_item_is_preserved_as_iterator_drift() -> None:
    plan = compile_codec_html(to_codec_html(_separated_template()), cache=False)
    page = (
        '<ul class="items"><li class="item">Alpha</li>'
        '<li class="separator">•</li></ul>'
    )

    result = assert_extract(plan, page)

    assert result.status == "drift"
    assert [(item.field, item.kind, item.reason) for item in result.drift] == [
        ("items", "iterator", "separator_without_following_item"),
    ]
    assert result.extracted == {"items": [{"label": "Alpha"}]}
    assert apply_residual(render(plan, result.extracted), result.residual) == page


@pytest.mark.parametrize("separator", [Template(parts=[]), Template(parts=[Hole(field="gap")])])
def test_separator_requires_a_leading_anchor(separator: Template) -> None:
    template = Template(parts=[
        "<ul>",
        Hole(
            field="items",
            kind="iter",
            item=Template(parts=["<li>", Hole(field="value"), "</li>"]),
            separator=separator,
        ),
        "</ul>",
    ])

    with pytest.raises(ValueError, match="iterator_separator_unanchored: items"):
        compile_codec_html(to_codec_html(template), cache=False)


def test_separator_iterator_item_can_nest_oneof() -> None:
    item = Template(parts=[
        '<li class="entry">',
        Hole(field="content", kind="oneof", arms=[
            ("link", Template(parts=['<a href="', Hole(field="url"), '">', Hole(field="title"), "</a>"])),
            ("text", Template(parts=["<span>", Hole(field="title"), "</span>"])),
        ]),
        "</li>",
    ])
    template = Template(parts=[
        "<ol>",
        Hole(
            field="entries",
            kind="iter",
            item=item,
            separator=Template(parts=['<li class="separator"><hr></li>']),
        ),
        "</ol>",
    ])
    record = {
        "entries": [
            {"content": {"form": "link", "url": "/one", "title": "One"}},
            {"content": {"form": "text", "title": "Two"}},
        ],
    }
    codec = to_codec_html(template)
    plan = compile_codec_html(codec, cache=False)
    page = (
        '<ol><li class="entry"><a href="/one">One</a></li>'
        '<li class="separator"><hr></li>'
        '<li class="entry"><span>Two</span></li></ol>'
    )

    assert to_codec_html(from_codec_html(codec)) == codec
    assert render(plan, record) == page
    result = assert_extract(plan, page)
    assert result.status == "ok"
    assert result.extracted == record
