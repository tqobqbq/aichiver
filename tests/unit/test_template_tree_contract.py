from webarchiver.site_ai.site_packages import _html_asserts_from_spec
from webarchiver.site_ai.template_tree.tool import induce_page_template, page_required_selectors


def _shop_samples(n=6):
    def page(i):
        return (
            f'<html><body><nav><a href="/">Home</a></nav>'
            f'<main><article class="product_page"><div class="product_main">'
            f'<h1>Item {i} title</h1><p class="price">${10 + i}.00</p></div>'
            f'<p class="description">Long description body number {i} that varies across pages here.</p>'
            f"</article></main><footer>(c) Shop</footer></body></html>"
        )

    return [{"url": f"https://shop.test/p/{i}", "html": page(i)} for i in range(n)]


def test_page_required_selectors_are_class_landmarks_from_the_template():
    selectors = page_required_selectors(induce_page_template(_shop_samples()))
    assert "article.product_page" in selectors
    assert all(" > " not in s and ":nth-of-type" not in s for s in selectors)


def test_html_asserts_use_template_landmarks_when_structure_present():
    spec = {"extraction_spec": {"selector_artifacts": []}}
    structure = induce_page_template(_shop_samples())
    asserts = _html_asserts_from_spec(spec, required_fields=["title"], template_structure=structure)
    assert "article.product_page" in asserts.page_required_selectors


def test_html_asserts_fall_back_to_defaults_without_structure():
    spec = {"extraction_spec": {"selector_artifacts": []}}
    asserts = _html_asserts_from_spec(spec, required_fields=["title"], template_structure=None)
    assert asserts.page_required_selectors == ["main", "article"]


def test_page_required_selectors_empty_for_no_template():
    assert page_required_selectors({"status": "no_template"}) == []
