"""Offline browser oracle for the source-HTML round-trip boundary.

HTML spelling differences are accepted when DOM, computed style and pixels stay
equal. CSS literals remain fixed anchors, while post-load JS mutation is outside
the source assertion/residual contract and must be checked by a browser oracle.
"""

from __future__ import annotations

import hashlib

import pytest

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal


playwright_sync = pytest.importorskip("playwright.sync_api")

_STYLE = (
    "html,body{margin:0;background:#fff;color:#111;font:16px/1.4 monospace}"
    "main{box-sizing:border-box;width:360px;padding:16px}"
    "h1{font-size:24px;line-height:28px;margin:0 0 8px}"
    "p{margin:0 0 12px}"
    "form{display:grid;grid-template-columns:60px 180px 56px;gap:8px;align-items:center}"
    "input,button{box-sizing:border-box;height:30px;font:14px monospace}"
)
_PREFIX = f'<!doctype html><html><head><meta charset="utf-8"><style>{_STYLE}</style></head><body>'
_SUFFIX = "</body></html>"
_RECORD = {"title": "Camera 7", "body": "Ready"}
_BODY_VARIANTS = (
    '<main class="page" data-view="detail"><h1>Camera 7</h1><p>Ready</p>'
    '<form action="/search" method="get" autocomplete="off"><label for="query">Query</label>'
    '<input id="query" name="q" type="text" value="fixed" required>'
    '<button type="submit">Go</button></form></main>',
    "<main data-view='detail' class='page'><h1>Camera 7</h1><p>Ready</p>"
    "<form autocomplete='off' method='get' action='/search'><label for='query'>Query</label>"
    "<input required value='fixed' type='text' name='q' id='query'>"
    "<button type='submit'>Go</button></form></main>",
    "<main data-view=detail class=page><h1>Camera 7</h1><p>Ready</p>"
    "<form autocomplete=off method=get action=/search><label for=query>Query</label>"
    "<input required value=fixed type=text name=q id=query>"
    "<button type=submit>Go</button></form></main>",
    """
    <main data-view="detail" class="page">
      <h1>Camera 7</h1>
      <p>Ready</p>
      <form autocomplete="off" method="get" action="/search">
        <label for="query">Query</label>
        <input required value="fixed" type="text" name="q" id="query">
        <button type="submit">Go</button>
      </form>
    </main>
    """,
)
_PAGES = tuple(_PREFIX + body + _SUFFIX for body in _BODY_VARIANTS)


def _plan():
    template = Template(parts=[
        _PREFIX,
        '<main class="page" data-view="detail"><h1>',
        Hole(field="title"),
        "</h1><p>",
        Hole(field="body"),
        '</p><form action="/search" method="get" autocomplete="off">'
        '<label for="query">Query</label>'
        '<input id="query" name="q" type="text" value="fixed" required>'
        '<button type="submit">Go</button></form></main>',
        _SUFFIX,
    ])
    return compile_codec_html(to_codec_html(template), cache=False)


@pytest.fixture(scope="module")
def browser():
    with playwright_sync.sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch(headless=True)
        except playwright_sync.Error as exc:
            pytest.skip(f"local Chromium is unavailable: {exc}")
        try:
            yield instance
        finally:
            instance.close()


def _capture(browser, html: str) -> tuple[dict, bytes]:
    context = browser.new_context(
        viewport={"width": 480, "height": 320},
        device_scale_factor=1,
        color_scheme="light",
        reduced_motion="reduce",
        offline=True,
    )
    page = context.new_page()
    try:
        page.set_content(html, wait_until="load")
        page.evaluate("document.fonts.ready")
        snapshot = page.evaluate(r"""
            () => {
              const compact = value => value.replace(/\s+/g, " ").trim();
              const node = element => ({
                tag: element.tagName.toLowerCase(),
                attributes: Object.fromEntries(
                  [...element.attributes]
                    .map(attribute => [attribute.name, attribute.value])
                    .sort(([left], [right]) => left.localeCompare(right))
                ),
                text: [...element.childNodes]
                  .filter(child => child.nodeType === Node.TEXT_NODE)
                  .map(child => compact(child.nodeValue || ""))
                  .filter(Boolean),
                children: [...element.children].map(node),
              });
              const style = selector => {
                const computed = getComputedStyle(document.querySelector(selector));
                return Object.fromEntries([
                  "display", "color", "backgroundColor", "fontFamily", "fontSize",
                  "lineHeight", "width", "height", "margin", "padding",
                  "gridTemplateColumns", "gap"
                ].map(key => [key, computed[key]]));
              };
              const form = document.querySelector("form");
              const input = document.querySelector("input");
              const button = document.querySelector("button");
              return {
                dom: node(document.querySelector("main")),
                text: compact(document.body.innerText),
                form: {
                  action: form.getAttribute("action"),
                  method: form.method,
                  autocomplete: form.autocomplete,
                  input: {
                    id: input.id,
                    name: input.name,
                    type: input.type,
                    value: input.value,
                    required: input.required,
                  },
                  buttonType: button.type,
                },
                computed: Object.fromEntries(
                  ["main", "h1", "p", "form", "input", "button"]
                    .map(selector => [selector, style(selector)])
                ),
              };
            }
        """)
        screenshot = page.screenshot(full_page=True, animations="disabled", caret="hide")
        return snapshot, screenshot
    finally:
        context.close()


def test_browser_rendering_and_codec_round_trip_ignore_html_spelling(browser) -> None:
    plan = _plan()
    canonical_html = render(plan, _RECORD)
    baseline_snapshot, baseline_screenshot = _capture(browser, canonical_html)
    baseline_pixels = hashlib.sha256(baseline_screenshot).digest()

    for page_html in _PAGES:
        result = assert_extract(plan, page_html)
        assert result.status == "ok"
        assert not result.drift
        assert result.extracted == _RECORD
        assert residual_round_trip_equal(
            render(plan, result.extracted),
            page_html,
            result.residual,
            result.masks,
        )

        snapshot, screenshot = _capture(browser, page_html)
        pixels = hashlib.sha256(screenshot).digest()
        assert snapshot == baseline_snapshot
        assert pixels == baseline_pixels


def test_css_literal_change_is_outside_render_invariant_spelling(browser) -> None:
    plan = _plan()
    changed = _PAGES[0].replace("color:#111", "color:#b00020", 1)

    result = assert_extract(plan, changed)
    assert result.status != "ok"
    assert result.drift

    baseline_snapshot, baseline_screenshot = _capture(browser, _PAGES[0])
    changed_snapshot, changed_screenshot = _capture(browser, changed)
    assert changed_snapshot["dom"] == baseline_snapshot["dom"]
    assert changed_snapshot["text"] == baseline_snapshot["text"]
    assert changed_snapshot["form"] == baseline_snapshot["form"]
    assert changed_snapshot["computed"] != baseline_snapshot["computed"]
    assert changed_screenshot != baseline_screenshot


def test_runtime_js_dom_mutation_is_outside_source_round_trip_contract(browser) -> None:
    plan = _plan()
    source_result = assert_extract(plan, _PAGES[0])
    assert source_result.status == "ok"
    assert residual_round_trip_equal(
        render(plan, source_result.extracted),
        _PAGES[0],
        source_result.residual,
        source_result.masks,
    )

    context = browser.new_context(
        viewport={"width": 480, "height": 320},
        device_scale_factor=1,
        offline=True,
    )
    page = context.new_page()
    try:
        page.set_content(_PAGES[0], wait_until="load")
        before = page.locator("main").evaluate("element => element.outerHTML")
        before_screenshot = page.screenshot(full_page=True, animations="disabled", caret="hide")
        page.evaluate("""
            () => {
              document.querySelector("h1").textContent = "Runtime mutation";
              document.querySelector("input").value = "changed";
              const aside = document.createElement("aside");
              aside.textContent = "Injected by runtime JS";
              document.querySelector("main").append(aside);
            }
        """)
        after = page.locator("main").evaluate("element => element.outerHTML")
        after_screenshot = page.screenshot(full_page=True, animations="disabled", caret="hide")
        assert after != before
        assert after_screenshot != before_screenshot
    finally:
        context.close()
