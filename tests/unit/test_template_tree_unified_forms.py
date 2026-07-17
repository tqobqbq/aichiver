from __future__ import annotations

from itertools import permutations

from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal


_SITE_PREFIX = (
    '<!doctype html><html><body><header class="site-header">'
    '<nav><a href="/">Home</a></nav></header>'
)
_SITE_SUFFIX = '<footer data-contract="stable">Stable footer</footer></body></html>'
_SINGLETON_MARKER = "EXPERIMENT-ONLY-SINGLETON"


def _article(index: int, *, singleton: bool = False) -> tuple[str, str]:
    extra = (
        f'<aside class="experiment"><strong>{_SINGLETON_MARKER}</strong></aside>'
        if singleton
        else ""
    )
    body = (
        '<article class="story"><header>'
        f'<h1>Article {index}</h1></header><section><p>Body {index}</p></section>'
        f'{extra}<aside><a href="/related/{index}">Related {index}</a></aside></article>'
    )
    return _SITE_PREFIX + body + _SITE_SUFFIX, body


def _table(index: int) -> tuple[str, str]:
    rows = "".join(
        f'<tr><td>Product {index}-{row}</td><td>{10 + index + row}</td></tr>'
        for row in range(2 + index % 2)
    )
    body = (
        '<table class="prices"><thead><tr><th>Product</th><th>Price</th></tr></thead>'
        f'<tbody>{rows}</tbody></table>'
    )
    return _SITE_PREFIX + body + _SITE_SUFFIX, body


def _detail(index: int, media: str) -> tuple[str, str]:
    if media == "video":
        fragment = f'<video controls src="/media/{index}.mp4"></video>'
    else:
        fragment = f'<img alt="Image {index}" src="/media/{index}.jpg">'
    html = (
        '<!doctype html><html><body><header class="site-header">Detail</header>'
        f'<main class="detail"><h1>Title {index}</h1><section class="media">{fragment}</section>'
        f'<p class="summary">Summary {index}</p></main>'
        '<footer data-contract="stable">Stable footer</footer></body></html>'
    )
    return html, fragment


def _direct_oneof(template: Template) -> Hole:
    oneofs = [hole for hole in template.holes() if hole.kind == "oneof"]
    assert len(oneofs) == 1
    oneof = oneofs[0]
    assert oneof.arms is not None and len(oneof.arms) == 2
    return oneof


def _frozen_text(template: Template) -> str:
    chunks: list[str] = []
    for part in template.parts:
        if isinstance(part, str):
            chunks.append(part)
        else:
            chunks.extend(_frozen_text(child) for child in part.subtemplates())
    return "".join(chunks)


def _record_values(value: object) -> list[str]:
    if isinstance(value, dict):
        return [item for key, child in value.items() if key != "form" for item in _record_values(child)]
    if isinstance(value, list):
        return [item for child in value for item in _record_values(child)]
    return [] if value is None else [str(value)]


def _matching_arms(oneof: Hole, fragment: str) -> list[str]:
    return [
        name
        for name, arm in oneof.arms or ()
        if assert_extract(arm, fragment).status == "ok"
    ]


def _assert_page_round_trip(template: Template, page: str) -> dict:
    plan = compile_codec_html(to_codec_html(template), cache=False)
    result = assert_extract(plan, page)
    assert result.status == "ok" and not result.drift
    assert residual_round_trip_equal(
        render(plan, result.extracted),
        page,
        result.residual,
        result.masks,
    )
    return result.extracted


def test_page_shapes_become_one_template_with_shared_chrome_outside_oneof() -> None:
    article_rows = [_article(index) for index in range(3)]
    table_rows = [_table(index) for index in range(3)]
    pages = [html for html, _fragment in (*article_rows, *table_rows)]

    [template] = induce(pages)
    oneof = _direct_oneof(template)

    assert template.sample_count == len(pages)
    assert template.parts == [_SITE_PREFIX, oneof, _SITE_SUFFIX]
    assert sorted(arm.sample_count for _name, arm in oneof.arms or ()) == [3, 3]
    codec = to_codec_html(template)
    assert to_codec_html(from_codec_html(codec)) == codec
    assert codec.count(_SITE_PREFIX) == codec.count(_SITE_SUFFIX) == 1

    article_name, article_arm = next(
        (name, arm) for name, arm in oneof.arms or () if "<article" in _frozen_text(arm)
    )
    table_name, table_arm = next(
        (name, arm) for name, arm in oneof.arms or () if "<table" in _frozen_text(arm)
    )
    assert article_name != table_name
    assert not any(hole.kind == "iter" for hole in article_arm.walk_holes())
    assert any(hole.kind == "iter" for hole in table_arm.walk_holes())
    assert {hole.field for hole in article_arm.walk_holes()} != {
        hole.field for hole in table_arm.walk_holes()
    }

    for expected_form, rows in ((article_name, article_rows), (table_name, table_rows)):
        for page, fragment in rows:
            assert _matching_arms(oneof, fragment) == [expected_form]
            record = _assert_page_round_trip(template, page)[oneof.field]
            assert record["form"] == expected_form
            assert _record_values(record)


def test_unified_page_codec_is_identical_for_every_input_permutation() -> None:
    pages = tuple(html for html, _fragment in (
        _article(0),
        _article(1),
        _table(0),
        _table(1),
    ))
    expected: str | None = None

    for ordered in permutations(pages):
        [template] = induce(ordered)
        codec = to_codec_html(template)
        if expected is None:
            expected = codec
        else:
            assert codec == expected


def test_singleton_variant_stays_in_the_maximal_arm_without_becoming_a_form() -> None:
    normal_articles = [_article(index) for index in range(3)]
    singleton = _article(99, singleton=True)
    tables = [_table(index) for index in range(3)]
    pages = [html for html, _fragment in (*normal_articles, *tables, singleton)]

    [template] = induce(pages)
    oneof = _direct_oneof(template)
    assert len(oneof.arms or ()) == 2
    assert _SINGLETON_MARKER in _frozen_text(template)

    normal_record = _assert_page_round_trip(template, normal_articles[0][0])[oneof.field]
    singleton_record = _assert_page_round_trip(template, singleton[0])[oneof.field]
    table_record = _assert_page_round_trip(template, tables[0][0])[oneof.field]
    assert singleton_record["form"] == normal_record["form"]
    assert singleton_record["form"] != table_record["form"]

    article_arm = next(
        arm for name, arm in oneof.arms or () if name == normal_record["form"]
    )
    assert any(
        hole.kind == "opt" and _SINGLETON_MARKER in _frozen_text(hole.body)
        for hole in article_arm.walk_holes()
        if hole.body is not None
    )


def test_shared_detail_chrome_uses_a_local_media_oneof_with_unique_arms() -> None:
    video_rows = [_detail(index, "video") for index in range(2)]
    image_rows = [_detail(index, "image") for index in range(2, 4)]
    pages = tuple(html for html, _fragment in (*video_rows, *image_rows))

    expected_codec: str | None = None
    for ordered in permutations(pages):
        [candidate] = induce(ordered)
        codec = to_codec_html(candidate)
        if expected_codec is None:
            expected_codec = codec
        else:
            assert codec == expected_codec

    [template] = induce(pages)
    oneof = _direct_oneof(template)
    outside = "".join(part for part in template.parts if isinstance(part, str))
    assert '<header class="site-header">Detail</header>' in outside
    assert '<section class="media">' in outside and "</section>" in outside
    assert '<p class="summary">' in outside
    assert '<footer data-contract="stable">Stable footer</footer>' in outside

    video_name, video_arm = next(
        (name, arm) for name, arm in oneof.arms or () if "<video" in _frozen_text(arm)
    )
    image_name, image_arm = next(
        (name, arm) for name, arm in oneof.arms or () if "<img" in _frozen_text(arm)
    )
    for arm in (video_arm, image_arm):
        arm_text = _frozen_text(arm)
        assert "<html" not in arm_text
        assert "<header" not in arm_text
        assert "<h1>" not in arm_text
        assert '<section class="media">' not in arm_text
        assert '<p class="summary">' not in arm_text
        assert "<footer" not in arm_text

    for expected_form, rows in ((video_name, video_rows), (image_name, image_rows)):
        for page, fragment in rows:
            assert _matching_arms(oneof, fragment) == [expected_form]
            extracted = _assert_page_round_trip(template, page)
            assert extracted[oneof.field]["form"] == expected_form
            values = _record_values(extracted)
            assert any(value.startswith("Title ") for value in values)
            assert any(value.startswith("Summary ") for value in values)
