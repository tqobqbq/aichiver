"""Template-with-holes model — the one artifact, four readings.

A ``Template`` is an ordered list of *parts*: literal HTML strings (FIXED,
byte-verbatim) interleaved with ``Hole``s (the data). The same object renders
forward (fill holes → HTML, §5), extracts backward (anchor-split a page → record,
§4), and serialises to a reviewable ``template.hbs`` + sidecar schema (§2).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace


@dataclass(slots=True)
class Hole:
    field: str                                   # field_name — the frozen record/render key (§10.1)
    kind: str = "var"                            # var | iter | opt | embedded
    content_kind: str = "atomic"                 # atomic | rich_html  (§10.3)
    item: "Template | None" = None               # iter: the item subtemplate
    body: "Template | None" = None               # opt: the optional block
    count: tuple[int, int, int] | None = None    # iter: (min, median, max)
    presence: float = 1.0
    samples: tuple[str, ...] = ()                # provenance only — NEVER rendered as data
    derived_from: tuple[str, ...] = ()           # §9: if set, value computed not stored
    derive_fn: str | None = None

    @property
    def stored(self) -> bool:
        return not self.derived_from


@dataclass(slots=True)
class Template:
    parts: list = field(default_factory=list)    # list[str | Hole]
    page_type: str = "type-0"
    sample_count: int = 0
    confidence: float = 0.0
    url_patterns: tuple[str, ...] = ()

    # --- traversal -------------------------------------------------------
    def holes(self):
        for p in self.parts:
            if isinstance(p, Hole):
                yield p

    def walk_holes(self):
        """Holes at every depth (descends iter items / opt bodies)."""
        for h in self.holes():
            yield h
            sub = h.item or h.body
            if sub is not None:
                yield from sub.walk_holes()

    @property
    def fields(self) -> dict[str, Hole]:
        return {h.field: h for h in self.holes()}

    def prune(self, drop: set[str]) -> "Template":
        """Hard-delete noise fields (§10.2): drop their holes, coalesce literals."""
        out: list = []
        for p in self.parts:
            if isinstance(p, Hole):
                if p.field in drop:
                    continue
                if p.item is not None:
                    p = replace(p, item=p.item.prune(drop))
                elif p.body is not None:
                    p = replace(p, body=p.body.prune(drop))
            if isinstance(p, str) and out and isinstance(out[-1], str):
                out[-1] += p
            else:
                out.append(p)
        return replace(self, parts=out)

    # --- forward reading: render template (§5) ---------------------------
    def to_hbs(self) -> str:
        out: list[str] = []
        for p in self.parts:
            if isinstance(p, str):
                out.append(p)
            elif p.kind == "iter":
                out.append("{{#each %s}}%s{{/each}}" % (p.field, p.item.to_hbs()))
            elif p.kind == "opt":
                out.append("{{#if %s}}%s{{/if}}" % (p.field, p.body.to_hbs()))
            elif p.content_kind == "rich_html":
                out.append("{{{%s}}}" % p.field)
            else:
                out.append("{{%s}}" % p.field)
        return "".join(out)

    # --- the schema reading: sidecar manifest (§2, drift contract) -------
    def sidecar(self) -> dict:
        return {
            "schema": "g3-wrapper-v1",
            "page_type": self.page_type,
            "sample_count": self.sample_count,
            "confidence": round(self.confidence, 3),
            "url_patterns": list(self.url_patterns),
            "fields": [_hole_schema(h) for h in self.holes()],
        }


def _hole_schema(h: Hole) -> dict:
    out: dict[str, object] = {"field": h.field, "kind": h.kind, "presence": round(h.presence, 3)}
    if h.kind == "var":
        out["content_kind"] = h.content_kind
    if h.derived_from:
        out["derived_from"] = list(h.derived_from)
        out["derive_fn"] = h.derive_fn
    if h.count is not None:
        out["count"] = {"min": h.count[0], "median": h.count[1], "max": h.count[2]}
    if h.item is not None:
        out["item"] = [_hole_schema(x) for x in h.item.holes()]
    if h.body is not None:
        out["body"] = [_hole_schema(x) for x in h.body.holes()]
    return out
