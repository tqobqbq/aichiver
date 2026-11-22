"""Template-with-holes model — the in-memory form behind codec.html.

A ``Template`` is an ordered list of *parts*: literal HTML strings (FIXED,
byte-verbatim) interleaved with ``Hole``s (the data). The same object renders
forward (fill holes → HTML, §5), extracts backward (anchor-split a page → record,
§4), and serialises to codec.html.
"""

from __future__ import annotations

import json

from dataclasses import dataclass, field


ASSERT_DEPTH_VALUES = frozenset({"deep", "structure", "self", "none"})


@dataclass(slots=True)
class Hole:
    field: str                                   # field_name — the frozen record/render key (§10.1)
    kind: str = "var"                            # var | iter | opt | scope | oneof | embedded
    content_kind: str = "atomic"                 # atomic | rich_html  (§10.3)
    item: "Template | None" = None               # iter: the item subtemplate
    separator: "Template | None" = None          # iter: fixed structure emitted between adjacent items
    body: "Template | None" = None               # opt / scope: the wrapped block
    arms: "list[tuple[str, Template]] | None" = None   # oneof: ordered (form_name, arm); declaration order = priority (§4.3)
    count: tuple[int, int, int] | None = None    # iter provenance: observed (min, median, max)
    min_count: int | None = None                 # iter runtime control: default = observed min
    max_count: int | None = None                 # iter runtime control: None means unbounded
    presence: float = 1.0
    samples: tuple[str, ...] = ()                # provenance only — NEVER rendered as data
    derive: list | None = None                   # §3.3: closed-vocabulary S-expression; if set, value is computed not stored
    embedded: str | None = None                  # §8: handler name if this hole is script-embedded data
    embedded_align: dict | None = None           # §4.3: {"constant": {path: val}, "data_paths": [...]} for a JSON carrier
    volatile: bool = False                       # §3.5: per-page-random (nonce/csrf) — induction *proposes*, never drops
    opaque: bool = False                         # §3.4: LLM-granted — assert the boundary node, ignore its subtree (R5)
    default: bool = False                        # §3.4: render from meta.defaults[name], never extract/store
    assert_depth: str = "deep"                   # §3.4 scope: deep | structure | none (self == opaque); R5 subtraction ladder
    extract: bool = True                         # §3.4 deep scope: data-wa--extract=false → assert but don't store values

    @property
    def stored(self) -> bool:
        return self.derive is None and not self.default

    @property
    def merges_into_parent(self) -> bool:
        return self.kind == "scope" and self.body is not None and self.extract and self.assert_depth == "deep"

    def subtemplates(self):
        """Child templates in declaration order (iter item/separator, body, oneof arms)."""
        for sub in (self.item, self.separator, self.body):
            if sub is not None:
                yield sub
        for _name, arm in self.arms or ():
            yield arm


@dataclass(slots=True)
class Template:
    parts: list = field(default_factory=list)    # list[str | Hole]
    page_type: str = "type-0"
    sample_count: int = 0
    confidence: float = 0.0
    url_patterns: tuple[str, ...] = ()
    meta: dict = field(default_factory=dict)     # algorithm metadata (asserts, derives, defaults, ...)

    # --- traversal -------------------------------------------------------
    def holes(self):
        for p in self.parts:
            if isinstance(p, Hole):
                yield p

    def walk_holes(self):
        """Holes at every depth (descends iter items / opt bodies / oneof arms)."""
        for h in self.holes():
            yield h
            for sub in h.subtemplates():
                yield from sub.walk_holes()

    @property
    def fields(self) -> dict[str, Hole]:
        return {h.field: h for h in self.holes()}


def default_value(meta: dict, field: str) -> str:
    defaults = meta.get("defaults")
    if not isinstance(defaults, dict):
        return ""
    value = defaults.get(field, "")
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "" if value is None else str(value)


def append_part(parts: list, value) -> None:
    if isinstance(value, str) and parts and isinstance(parts[-1], str):
        parts[-1] += value
    elif value != "":
        parts.append(value)


def literal_html(parts: list) -> str:
    out: list[str] = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
            continue
        for child in part.subtemplates():
            out.append(literal_html(child.parts))
    return "".join(out)
