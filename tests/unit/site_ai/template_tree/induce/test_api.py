import gc

from aichiver.site_ai.template_tree import assert_extract


def test_induction_gc_guard_restores_the_callers_gc_state() -> None:
    from aichiver.site_ai.template_tree.induce.api import _induction_gc_guard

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

    induce_mod = import_module("aichiver.site_ai.template_tree.induce.api")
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


def test_iterator_recursive_alignment_budget_preserves_extractability(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("aichiver.site_ai.template_tree.induce.api")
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
