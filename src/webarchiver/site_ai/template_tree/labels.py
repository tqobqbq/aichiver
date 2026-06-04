"""Apply the LLM's labelling decisions to an induced template (§8/§9/§10).

The deterministic engine produces a template with provisional field names and
all holes. The LLM returns a small per-field decision; this folds it in — rename
(frozen key, §10.1), hard-delete noise (§10.2), set content_kind (§10.3), mark
derived (§9). Pure over a labels dict, so it is fully testable without the LLM.
"""

from __future__ import annotations

from webarchiver.site_ai.template_tree.model import Template

# labels: {provisional_field: {label?: useful|noise, name?: str,
#                              content_kind?: atomic|rich_html,
#                              derived_from?: [str], derive_fn?: str}}


def apply_labels(template: Template, labels: dict) -> Template:
    noise = {f for f, spec in labels.items() if spec.get("label") == "noise"}
    t = template.prune(noise) if noise else template
    for h in t.walk_holes():
        spec = labels.get(h.field)
        if not spec:
            continue
        if spec.get("content_kind"):
            h.content_kind = spec["content_kind"]
        if "derived_from" in spec:
            h.derived_from = tuple(spec["derived_from"])
            h.derive_fn = spec.get("derive_fn")
        if spec.get("name"):                     # rename last — provisional key resolved the spec
            h.field = spec["name"]
    return t
