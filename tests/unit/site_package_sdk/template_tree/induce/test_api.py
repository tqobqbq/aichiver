import gc

from site_package_sdk.template_tree import assert_extract


def test_induction_gc_guard_restores_the_callers_gc_state() -> None:
    from site_package_sdk.template_tree.induce.api import _induction_gc_guard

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


def test_default_induction_recovers_after_alignment_budget(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.api")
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

    assert templates
    assert calls > 0
    assert all(any(assert_extract(template, page).status == "ok" for template in templates) for page in pages)


def test_budget_failure_in_second_build_restarts_both_build_attempts(monkeypatch):
    from importlib import import_module

    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.model import Template

    api = import_module("site_package_sdk.template_tree.induce.api")
    sparse = api._indexed_lcs
    calls = []

    def build(_pages, _urls, _page_type, *, allow_iterators, lcs):
        calls.append((allow_iterators, lcs))
        if lcs is sparse and not allow_iterators:
            raise api._LcsBudgetExceeded("second build")
        return Template(parts=["<main>fixed</main>"], meta={"accepted": lcs is api._lcs})

    monkeypatch.setattr(api, "_build_template", build)
    monkeypatch.setattr(api, "_candidate_is_self_consistent", lambda template, _pages: template.meta["accepted"])
    pages = [tokenize("<main>fixed</main>")] * 2

    result = api._certified_candidates(pages, ["", ""], (0, 1), lcs=sparse)

    assert calls == [(True, sparse), (False, sparse), (True, api._lcs)]
    assert len(result) == 1 and result[0][0] == (0, 1)


def test_iterator_recursive_alignment_budget_preserves_extractability(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.api")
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

    assert recursive_calls > 0
    assert all(assert_extract(default[0], page_html).status == "ok" for page_html in pages)
