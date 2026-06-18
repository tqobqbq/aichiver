from webarchiver.site_ai.template_tree import induce, render
from webarchiver.site_ai.template_tree.residual import (
    apply_residual,
    residual_bytes,
    residual_for_page,
)


def _shop(i):
    rel = "".join(f'<li class="card">r{r}</li>' for r in range(3 + i % 3))
    return (f'<html><body><main><div class="product"><h1>Item {i}</h1>'
            f'<p class="price">${10 + i}.00</p></div><ul class="related">{rel}</ul>'
            f"<footer>Tom &amp; Jerry</footer></main></body></html>")


def _tree():
    return induce([{"html": _shop(i)} for i in range(6)])[0]


def test_residual_reconstructs_a_clean_page_byte_exact():
    t = _tree()
    page = _shop(99)
    record, res = residual_for_page(t, page)
    assert apply_residual(render(t, record), res) == page


def test_residual_reconstructs_a_prettified_page_byte_exact():
    t = _tree()                                         # induced from compact HTML
    page = _shop(99).replace("><", ">\n  <")            # reindented deploy
    record, res = residual_for_page(t, page)
    assert apply_residual(render(t, record), res) == page
    assert residual_bytes(res) > 0                      # the added whitespace lives in the residual


def test_residual_reconstructs_entity_bearing_text():
    t = _tree()
    page = _shop(5)                                     # footer has Tom &amp; Jerry (render double-escapes it)
    record, res = residual_for_page(t, page)
    assert apply_residual(render(t, record), res) == page
