import json

from webarchiver.site_ai.site_packages import _persist_render_template
from webarchiver.site_ai.template_tree import extract, induce, render
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.tool import compile_template_artifact, render_from_artifact


def _samples(n=6):
    def page(i):
        return f'<html><body><main><h1>Item {i}</h1><p class="price">${10 + i}.00</p></main></body></html>'
    return [{"html": page(i)} for i in range(n)]


def test_template_to_dict_roundtrip_preserves_render_and_hbs():
    t = induce(_samples())[0]
    rec = {h.field: "X" for h in t.holes() if h.kind == "var"}
    t2 = Template.from_dict(t.to_dict())
    assert t2.to_hbs() == t.to_hbs()
    assert render(t2, rec) == render(t, rec)


def test_compile_artifact_and_render_from_artifact_round_trip():
    samples = _samples()
    artifact = compile_template_artifact(samples)
    assert artifact and artifact["parts"]
    page = '<html><body><main><h1>Item 9</h1><p class="price">$19.00</p></main></body></html>'
    rec = extract(induce(samples)[0], page)
    assert render_from_artifact(artifact, rec) == page   # stored template renders the page back


def test_persist_render_template_writes_contract(tmp_path):
    structure = {"status": "ok", "templates": [{"template": compile_template_artifact(_samples())}]}
    _persist_render_template(tmp_path, structure)
    artifact = json.loads((tmp_path / "contracts" / "template.json").read_text())
    assert artifact["parts"]


def test_persist_render_template_noop_without_artifact(tmp_path):
    _persist_render_template(tmp_path, {"status": "ok", "templates": [{"fields": []}]})
    assert not (tmp_path / "contracts" / "template.json").exists()


def test_site_script_loads_wrapper_template_with_fallback(tmp_path):
    from scripts.system.site_script_base import SiteScript

    class _S(SiteScript):
        package_dir = str(tmp_path)

    assert _S()._wrapper_template() is None        # no template.json → fall back to render_records
    (tmp_path / "contracts").mkdir(parents=True, exist_ok=True)
    (tmp_path / "contracts" / "template.json").write_text(json.dumps(compile_template_artifact(_samples())))
    tmpl = _S()._wrapper_template()
    assert tmpl is not None and list(tmpl.holes())
