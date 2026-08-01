import json
from types import SimpleNamespace

from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.template_tree import extract, induce, render
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import clear_plan_cache, compile_codec_html


def _samples(n=6):
    def page(i):
        return f'<html><body><main><h1>Item {i}</h1><p class="price">${10 + i}.00</p></main></body></html>'

    return [{"html": page(i)} for i in range(n)]


def test_codec_roundtrip_preserves_render_and_artifact():
    t = induce(_samples())[0]
    rec = {h.field: "X" for h in t.holes() if h.kind == "var"}
    codec = to_codec_html(t)
    t2 = from_codec_html(codec)
    assert to_codec_html(t2) == codec
    assert render(t2, rec) == render(t, rec)


def test_codec_artifact_round_trip_renders_from_persisted_template():
    template = induce(_samples())[0]
    artifact = to_codec_html(template)
    persisted = from_codec_html(artifact)
    page = '<html><body><main><h1>Item 9</h1><p class="price">$19.00</p></main></body></html>'
    rec = extract(persisted, page)
    assert render(persisted, rec) == page


def test_plan_executes_extract_and_render_from_compiled_codec():
    clear_plan_cache()
    artifact = to_codec_html(induce(_samples())[0])
    plan = compile_codec_html(artifact)
    page = '<html><body><main><h1>Item 9</h1><p class="price">$19.00</p></main></body></html>'
    rec = extract(plan, page)
    assert render(plan, rec) == page


def test_plan_render_uses_compiled_render_ops():
    plan = compile_codec_html(to_codec_html(Template(parts=["<h1>", Hole(field="title"), "</h1>"])))
    plan.template.parts[:] = ["BROKEN"]

    assert render(plan, {"title": "Compiled"}) == "<h1>Compiled</h1>"


def test_site_script_loads_routed_codec_plan(tmp_path):
    from scripts.system.site_script_base import SiteScript

    class _S(SiteScript):
        package_dir = str(tmp_path)
        script_provenance_path = str(tmp_path / "0.py")

    assert _S()._routed_codec_plan() is None
    (tmp_path / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    (tmp_path / "0.codec.html").write_text(to_codec_html(induce(_samples())[0]), encoding="utf-8")
    plan = _S()._routed_codec_plan()
    assert plan is not None and list(plan.holes())


def test_site_script_routed_codec_plan_does_not_swallow_bad_codec(tmp_path):
    from scripts.system.site_script_base import SiteScript

    (tmp_path / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    (tmp_path / "0.codec.html").write_text("<main>not a codec</main>", encoding="utf-8")

    class _S(SiteScript):
        package_dir = str(tmp_path)
        script_provenance_path = str(tmp_path / "0.py")

    try:
        _S()._routed_codec_plan()
    except ValueError as exc:
        assert "missing webarchiver+codec" in str(exc)
    else:
        raise AssertionError("malformed routed codec must fail closed")


def test_site_script_routed_codec_plan_does_not_guess_single_codec_for_wrong_script_path(tmp_path):
    from scripts.system.site_script_base import SiteScript

    (tmp_path / "0.py").write_text("# existing crawler\n", encoding="utf-8")
    (tmp_path / "0.codec.html").write_text(to_codec_html(induce(_samples())[0]), encoding="utf-8")

    class _S(SiteScript):
        package_dir = str(tmp_path)
        script_provenance_path = str(tmp_path / "1.py")

    plan = _S()._routed_codec_plan()
    assert plan is None


def test_site_script_routed_codec_plan_delegates_to_load_codec(tmp_path, monkeypatch):
    from scripts.system.site_script_base import SiteScript

    plan = compile_codec_html(to_codec_html(induce(_samples())[0]))
    calls = []

    def load_codec(package_dir, *, script_path=None):
        calls.append((package_dir, script_path))
        return plan

    monkeypatch.setattr("webarchiver.site_ai.codec_loader.load_codec", load_codec)

    class _S(SiteScript):
        package_dir = str(tmp_path)
        script_provenance_path = str(tmp_path / "0.py")

    script = _S()
    assert script._routed_codec_plan() is plan
    assert script._routed_codec_plan() is plan
    assert calls == [(tmp_path, str(tmp_path / "0.py")), (tmp_path, str(tmp_path / "0.py"))]


def test_site_script_public_render_sanitizes_codec_output(tmp_path):
    from scripts.system.site_script_base import SiteScript

    (tmp_path / "manifest.json").write_text(
        json.dumps({"apex_hostname": "example.com", "apex_domain_id": 7, "package_version": "v1"}),
        encoding="utf-8",
    )
    (tmp_path / "0.py").write_text("# routed crawler\n", encoding="utf-8")
    template = Template(parts=[
        "<article><h1>",
        Hole(field="title"),
        "</h1><section>",
        Hole(field="body", content_kind="rich_html"),
        "</section></article>",
    ])
    template = prepare_codec_template(template, apex_hostname="example.com")
    (tmp_path / "0.codec.html").write_text(to_codec_html(template), encoding="utf-8")

    class _S(SiteScript):
        package_dir = str(tmp_path)
        script_provenance_path = str(tmp_path / "0.py")

    rows = [
        SimpleNamespace(
            record_json={
                "record_key": "r1",
                "source_url": "https://example.com/a",
                "title": '<span onclick="bad()">Title</span>',
                "body": '<p>Body<script>bad()</script><a href="javascript:bad()">x</a></p>',
            },
            record_type="article",
        )
    ]
    rendered = _S()._render_rows(rows)
    html = rendered["html"]

    assert "<span>Title</span>" in html
    assert "<p>Body<a href=\"\">x</a></p>" in html
    assert "script" not in html.lower()
    assert "onclick" not in html.lower()
    assert "javascript:" not in html.lower()
    assert rendered["template_version"] == "codec.html"
