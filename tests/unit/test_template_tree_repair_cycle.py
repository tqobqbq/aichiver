from __future__ import annotations

from itertools import permutations

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce, induce_legacy


def _page(index: int, release: str) -> str:
    return (
        "<html><body><header>Stable navigation</header><main>"
        f"<h1>Title {index}</h1>"
        f'<aside data-release="{release}">Release {release}</aside>'
        "</main><footer>Stable footer</footer></body></html>"
    )


def _codec(inducer, pages: list[str]) -> str:
    templates = inducer(pages)
    assert len(templates) == 1
    return to_codec_html(templates[0])


def test_drift_repair_reinduces_without_historical_regression() -> None:
    historical = [_page(0, "A"), _page(1, "A")]
    drift_page = _page(2, "B")
    untouched_final = _page(3, "C")

    initial = induce(historical)[0]
    assert to_codec_html(initial) == _codec(induce_legacy, historical)
    assert "Release A" in to_codec_html(initial)
    assert all(assert_extract(initial, page).status == "ok" for page in historical)
    assert assert_extract(initial, drift_page).status == "drift"

    repair_history = [*historical, drift_page]
    repaired = induce(repair_history)[0]
    repaired_codec = to_codec_html(repaired)
    assert repaired_codec == _codec(induce_legacy, repair_history)
    assert "Release A" not in repaired_codec
    assert "<header>Stable navigation</header>" in repaired_codec
    assert "<footer>Stable footer</footer>" in repaired_codec
    assert all(assert_extract(repaired, page).status == "ok" for page in repair_history)
    assert assert_extract(repaired, untouched_final).status == "ok"

    assert {
        _codec(induce, list(ordered_pages))
        for ordered_pages in permutations(repair_history)
    } == {repaired_codec}


def test_k_comparison_uses_one_fixed_final_test_set() -> None:
    train_pool = [
        _page(0, "A"),
        _page(1, "A"),
        _page(2, "B"),
        _page(3, "C"),
    ]
    final_test = (_page(10, "D"), _page(11, "E"))
    results: dict[int, tuple[str, ...]] = {}

    for count in (2, 3, 4):
        induction = train_pool[:count]
        template = induce(induction)[0]
        assert to_codec_html(template) == _codec(induce_legacy, induction)
        assert all(assert_extract(template, page).status == "ok" for page in induction)
        results[count] = tuple(assert_extract(template, page).status for page in final_test)

    assert results == {
        2: ("drift", "drift"),
        3: ("ok", "ok"),
        4: ("ok", "ok"),
    }
