import pytest

from site_package_sdk.template_tree import assert_extract, induce
from site_package_sdk.template_tree.codec import to_codec_html


@pytest.mark.parametrize("check", ["_candidate_is_self_consistent", "_candidate_is_lossless"])
def test_original_and_serialized_plans_share_one_index_per_page(monkeypatch, check):
    from unittest.mock import Mock

    from site_package_sdk.template_tree.induce import certification
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.model import Template

    html = "<span>example</span>"
    index = Mock(wraps=certification.canonicalize)
    monkeypatch.setattr(certification, "canonicalize", index)
    assert getattr(certification, check)(Template(parts=[html]), [tokenize(html)])
    index.assert_called_once_with(html)


def test_induction_never_returns_an_uncertified_single_candidate(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.api")
    monkeypatch.setattr(induce_mod, "_candidate_is_self_consistent", lambda *_args: False)

    with pytest.raises(RuntimeError, match="failed self-consistency for a single sample"):
        induce(["<html><body><main>fixed</main></body></html>"])


def test_envelope_certification_stops_at_first_ranked_lossless_candidate(monkeypatch):
    from importlib import import_module

    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.model import Template

    api = import_module("site_package_sdk.template_tree.induce.api")
    rejected = Template(parts=["<main>builder</main>"])
    dense = Template(parts=["<main>dense</main>"], meta={"rank": 1})
    conservative = Template(parts=["<main>conservative</main>"], meta={"rank": 0})
    hybrid = Template(parts=["<main>hybrid</main>"], meta={"rank": 2})
    checked = []

    monkeypatch.setattr(api, "_build_template", lambda *_args, **_kwargs: rejected)
    monkeypatch.setattr(api, "_candidate_is_self_consistent", lambda *_args: False)
    monkeypatch.setattr(api, "_anchor_envelope_templates", lambda *_args: (dense, conservative))
    monkeypatch.setattr(api, "_hybrid_structural_templates", lambda *_args, **_kwargs: [hybrid, hybrid])
    monkeypatch.setattr(api, "_hybrid_candidate_key", lambda template: template.meta["rank"])

    def certify(template, _pages):
        checked.append(template)
        return True

    monkeypatch.setattr(api, "_candidate_is_lossless", certify)
    pages = [tokenize("<main>page</main>")] * 2

    result = api._certified_candidates(pages, ["", ""], (0, 1))

    assert result == [((0, 1), hybrid)]
    assert checked == [hybrid]


def test_induction_self_consistency_gate_does_not_pollute_plan_cache():
    from site_package_sdk.template_tree.plan import clear_plan_cache, plan_cache_info

    clear_plan_cache()
    induce([
        "<html><body><main><h1>First</h1></main></body></html>",
        "<html><body><main><h1>Second</h1></main></body></html>",
    ])

    assert plan_cache_info()["size"] == 0


def test_failed_iterator_candidate_falls_back_to_structured_no_iterator_template(monkeypatch):
    from importlib import import_module

    from site_package_sdk.template_tree.plan import compile_codec_html

    induce_mod = import_module("site_package_sdk.template_tree.induce.api")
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
