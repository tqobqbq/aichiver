"""LLM-callable surface for the template-wrapper engine.

``induce_page_template`` returns a compact, data-forward view (each field with a
few real sample values, no raw HTML) so the model labels useful vs noise and
names fields. ``assert_page_against_template`` reports drift; ``extract`` /
``render`` are the two directions of the one artifact. Pure functions over
samples — DB/storage plumbing stays in site_ai.tools.
"""

from __future__ import annotations

from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract, extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.lex import tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.render import render


def induce_page_template(samples: list[dict], *, full_tree: bool = False) -> dict:
    templates = induce(samples)
    if not templates:
        return {"status": "no_template", "reason": "no_parseable_samples", "sample_count": len(samples)}
    return {
        "status": "ok",
        "page_type_count": len(templates),
        "templates": [_compact(t, full_tree=full_tree) for t in templates],
    }


def assert_page_against_template(samples: list[dict], html: str) -> dict:
    templates = induce(samples)
    if not templates:
        return {"status": "no_template", "reason": "no_parseable_samples"}
    return assert_extract(templates[0], html).to_json()


def induce_page_codec(samples: list[dict], *, page_type: str | None = None) -> dict:
    """Induce templates and return the codec.html artifact + a region digest the LLM edits (§7.2)."""
    templates = induce(samples)
    if not templates:
        return {"status": "no_template", "reason": "no_parseable_samples", "sample_count": len(samples)}
    chosen = next((t for t in templates if t.page_type == page_type), templates[0])
    return {
        "status": "ok",
        "page_type_count": len(templates),
        "codec_html": to_codec_html(chosen),
        "region_digest": _region_digest(chosen),
        "samples_used": chosen.sample_count,
    }


def assert_codec(codec_html: str, html: str) -> dict:
    """Self-check a codec.html artifact against one page (§7.2): the LLM's edit→check loop.

    Unlike assert_page_against_template (which re-induces from samples), this eats the
    *artifact* — so the agent can validate the codec it just edited.
    """
    return assert_extract(from_codec_html(codec_html), html).to_json()


def _region_digest(t: Template) -> list[dict]:
    """One row per hole — address, kind, role hint, samples, count — the LLM's decision view (§7.2)."""
    return [_field(h) for h in t.holes()]


def extract_record(samples: list[dict], html: str) -> dict:
    templates = induce(samples)
    if not templates:
        return {"status": "no_template"}
    return {"status": "ok", "record": extract(templates[0], html)}


def render_record(samples: list[dict], html: str) -> dict:
    """Round-trip: induce → extract this page → render back to HTML (fidelity check)."""
    templates = induce(samples)
    if not templates:
        return {"status": "no_template"}
    t = templates[0]
    return {"status": "ok", "html": render(t, extract(t, html))}


def compile_template_artifact(samples: list[dict]) -> dict | None:
    """The persistable renderable artifact (parts) for the primary page-type (§6)."""
    templates = induce(samples)
    return templates[0].to_dict() if templates else None


def render_from_artifact(template_artifact: dict, record: dict) -> str:
    """Render a stored template artifact against a record (runtime render, §5)."""
    return render(Template.from_dict(template_artifact), record or {})


def _compact(t: Template, *, full_tree: bool) -> dict:
    view: dict = {
        "page_type": t.page_type,
        "sample_count": t.sample_count,
        "confidence": round(t.confidence, 3),
        "url_patterns": list(t.url_patterns),
        "landmarks": _landmarks(t),
        "fields": [_field(h) for h in t.holes()],
    }
    if full_tree:
        view["codec_html"] = to_codec_html(t)    # the single annotated-HTML artifact (§1, R6)
        view["hbs"] = t.to_hbs()
        view["sidecar"] = t.sidecar()
        view["template"] = t.to_dict()       # renderable artifact for package persistence (§6)
    return view


def _field(h: Hole) -> dict:
    out: dict = {"field": h.field, "kind": h.kind, "presence": round(h.presence, 3)}
    if h.kind == "var":
        out["content_kind"] = h.content_kind
        if h.samples:
            out["samples"] = list(h.samples)          # data-forward LLM view
    if h.count is not None:
        out["count"] = {"min": h.count[0], "median": h.count[1], "max": h.count[2]}
    if h.item is not None:
        out["item_fields"] = [_field(x) for x in h.item.holes()]
    return out


def _landmarks(t: Template, *, limit: int = 6) -> list[str]:
    """Robust class-bearing container selectors (e.g. ``article.product_page``)."""
    out: list[str] = []
    for part in t.parts:
        if not isinstance(part, str):
            continue
        for tok in tokenize(part):
            if tok.kind == "open" and tok.classes:
                sel = f"{tok.name}.{tok.classes[-1]}"
                if sel not in out:
                    out.append(sel)
    return out[:limit]


def page_required_selectors(template_structure: dict, *, limit: int = 6) -> list[str]:
    """Derive landmark selectors from an induced view (for HtmlStructureAsserts)."""
    templates = template_structure.get("templates") if isinstance(template_structure, dict) else None
    if not isinstance(templates, list) or not templates or not isinstance(templates[0], dict):
        return []
    return list(templates[0].get("landmarks", []))[:limit]
