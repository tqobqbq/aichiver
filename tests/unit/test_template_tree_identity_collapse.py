import importlib
import random

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.record_addresses import (
    duplicate_stored_record_addresses,
)
from webarchiver.site_ai.template_tree.relations import collapse_exact_equal_fields
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import apply_residual


def _equal_page(index: int) -> str:
    value = f"item-{index}"
    return (
        '<html><body><main data-layout="stable"><h1>'
        f"{value}</h1><a href=\"/p/{value}\">{value}</a>"
        "<footer>shared literal footer</footer></main></body></html>"
    )


def _literal_bytes(template: Template) -> int:
    return sum(
        len(part.encode())
        if isinstance(part, str)
        else sum(_literal_bytes(child) for child in part.subtemplates())
        for part in template.parts
    )


def test_production_identity_collapse_preserves_maximality_order_and_one_induction(
    monkeypatch,
):
    induce_module = importlib.import_module(
        "webarchiver.site_ai.template_tree.induce"
    )
    tool_module = importlib.import_module("webarchiver.site_ai.template_tree.tool")
    samples = [{"url": f"https://x.test/{i}", "html": _equal_page(i)} for i in range(6)]

    with monkeypatch.context() as patch:
        patch.setattr(induce_module, "collapse_exact_equal_fields", lambda *_args: 0)
        before = induce_module.induce(samples)[0]
    after = induce_module.induce(samples)[0]

    assert _literal_bytes(after) == _literal_bytes(before)
    assert [part for part in after.parts if isinstance(part, str)] == [
        part for part in before.parts if isinstance(part, str)
    ]
    assert sum(hole.derive is not None for hole in after.walk_holes()) == 1
    assert duplicate_stored_record_addresses(after) == ()

    shuffled = list(samples)
    random.Random(20260717).shuffle(shuffled)
    codecs = {
        to_codec_html(induce(order)[0])
        for order in (samples, list(reversed(samples)), shuffled)
    }
    assert len(codecs) == 1

    calls = 0
    real_induce = tool_module.induce

    def counted(input_samples):
        nonlocal calls
        calls += 1
        return real_induce(input_samples)

    monkeypatch.setattr(tool_module, "induce", counted)
    artifact = tool_module.induce_page_codec(samples)
    assert artifact["status"] == "ok"
    assert calls == 1
    derived_rows = [
        row for row in artifact["region_digest"] if row.get("derived_from")
    ]
    assert len(derived_rows) == 1
    assert derived_rows[0]["stored"] is False
    assert next(
        row
        for row in artifact["region_digest"]
        if row["field"] == derived_rows[0]["derived_from"]
    )["stored"] is True


def test_identity_derive_detects_future_inequality_and_residual_replays_bytes():
    pages = [_equal_page(index) for index in range(6)]
    template = induce(pages)[0]
    derived = [hole for hole in template.walk_holes() if hole.derive is not None]

    assert len(derived) == 1
    target = derived[0]
    assert target.derive[0] == "identity"
    source = target.derive[1]["field"]
    assert next(hole for hole in template.walk_holes() if hole.field == source).stored

    future = _equal_page(9).replace(">item-9</a>", ">different</a>")
    result = assert_extract(template, future)
    assert result.status == "drift"
    assert any(
        item.field == target.field
        and item.kind == "derive"
        and item.reason == "derive_mismatch"
        for item in result.drift
    )
    rendered = render(template, result.extracted)
    assert apply_residual(rendered, result.residual) == future


def test_exact_collapse_rejects_constant_coincidence_and_partial_equality():
    def template() -> Template:
        return Template(parts=[
            "<main><i>",
            Hole(field="semantic_left"),
            "</i><b>",
            Hole(field="semantic_right"),
            "</b></main>",
        ])

    constant = ["<main><i>same</i><b>same</b></main>"] * 3
    constant_template = template()
    assert collapse_exact_equal_fields(constant_template, constant) == 0
    assert all(hole.derive is None for hole in constant_template.walk_holes())

    partial = [
        "<main><i>v0</i><b>v0</b></main>",
        "<main><i>v1</i><b>w1</b></main>",
        "<main><i>v2</i><b>v2</b></main>",
    ]
    partial_template = template()
    assert collapse_exact_equal_fields(partial_template, partial) == 0
    assert all(hole.derive is None for hole in partial_template.walk_holes())

    one_page_scope = Template(parts=[
        "<main>",
        Hole(
            field="promo",
            kind="opt",
            body=Template(parts=[
                "<aside><i>",
                Hole(field="left"),
                "</i><b>",
                Hole(field="right"),
                "</b></aside>",
            ]),
        ),
        "</main>",
    ])
    optional_samples = [
        "<main><aside><i>v0</i><b>v0</b></aside></main>",
        "<main></main>",
        "<main></main>",
    ]
    assert collapse_exact_equal_fields(one_page_scope, optional_samples) == 0
    assert all(hole.derive is None for hole in one_page_scope.walk_holes())


def test_identity_collapse_obeys_nested_and_transparent_record_scopes():
    pages = [
        "<html><body><ul>"
        + "".join(
            f"<li><span>v{page}-{item}</span><b>v{page}-{item}</b></li>"
            for item in range(3)
        )
        + "</ul></body></html>"
        for page in range(4)
    ]
    iterator_template = induce(pages)[0]
    iterator = next(hole for hole in iterator_template.holes() if hole.kind == "iter")
    item_holes = list(iterator.item.holes())
    assert item_holes[0].stored
    assert item_holes[1].derive == ["identity", {"field": item_holes[0].field}]
    assert all(assert_extract(iterator_template, page).status == "ok" for page in pages)
    assert duplicate_stored_record_addresses(iterator_template) == ()
    iterator_plan = compile_codec_html(to_codec_html(iterator_template), cache=False)
    rule = iterator_plan.derive_for(item_holes[1].field)
    assert rule is not None
    assert rule.fn == ["identity", {"field": item_holes[0].field}]
    assert rule.match == "exact"
    assert rule.policy == "hard_fail"

    transparent = Template(parts=[
        "<main>",
        Hole(
            field="box",
            kind="scope",
            body=Template(parts=["<i>", Hole(field="inner"), "</i>"]),
        ),
        "<b>",
        Hole(field="outer"),
        "</b></main>",
    ])
    samples = [f"<main><i>v{i}</i><b>v{i}</b></main>" for i in range(3)]
    assert collapse_exact_equal_fields(transparent, samples) == 1
    assert transparent.fields["outer"].derive == ["identity", {"field": "inner"}]
    transparent_plan = compile_codec_html(to_codec_html(transparent), cache=False)
    assert transparent_plan.derive_for("outer") is not None

    illegal_reverse = Template(parts=[
        "<main><b>",
        Hole(field="outer"),
        "</b>",
        Hole(
            field="box",
            kind="scope",
            body=Template(parts=["<i>", Hole(field="inner"), "</i>"]),
        ),
        "</main>",
    ])
    reverse_samples = [f"<main><b>v{i}</b><i>v{i}</i></main>" for i in range(3)]
    assert collapse_exact_equal_fields(illegal_reverse, reverse_samples) == 0
    assert illegal_reverse.fields["outer"].derive is None
    assert illegal_reverse.fields["box"].body.fields["inner"].derive is None
