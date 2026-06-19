"""Render a record back into HTML by filling the template's holes (§5).

Forward reading of the one artifact: literals emit verbatim, holes take their
value from the record (derived holes are computed here, §9). Pure stdlib — a
tiny Mustache-subset, no heavy dependency.
"""

from __future__ import annotations

from html import escape

from webarchiver.site_ai.template_tree.derive import resolve
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.safety import sanitize


def render(template: Template, record: dict) -> str:
    return _render(template, record or {})


def _render(template: Template, record: dict) -> str:
    out: list[str] = []
    for p in template.parts:
        if isinstance(p, str):
            out.append(p)
            continue
        if p.opaque:
            continue                       # §3.4/R5: opaque content is declared-ignored, not reproduced
        if p.kind == "iter":
            for item in record.get(p.field) or []:
                out.append(_render(p.item, item if isinstance(item, dict) else {}))
        elif p.kind == "opt":
            sub = record.get(p.field)
            if sub:
                out.append(_render(p.body, sub if isinstance(sub, dict) else record))
        elif p.kind == "scope":
            out.append(_render(p.body, record))   # transparent wrapper: render its body against the same record
        else:
            value = resolve(p, record)
            out.append(sanitize(value) if p.content_kind == "rich_html" else escape(str(value)))
    return "".join(out)
