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
    kind: str = "var"                            # var | iter | opt | scope | embedded
    content_kind: str = "atomic"                 # atomic | rich_html  (§10.3)
    item: "Template | None" = None               # iter: the item subtemplate
    body: "Template | None" = None               # opt / scope: the wrapped block
    count: tuple[int, int, int] | None = None    # iter: (min, median, max)
    presence: float = 1.0
    samples: tuple[str, ...] = ()                # provenance only — NEVER rendered as data
    derive: list | None = None                   # §3.3: closed-vocabulary S-expression; if set, value is computed not stored
    embedded: str | None = None                  # §8: handler name if this hole is script-embedded data
    embedded_align: dict | None = None           # §4.3: {"constant": {path: val}, "data_paths": [...]} for a JSON carrier
    field_assert: dict | None = None             # the per-field source assert (FieldSourceAssert shape)
    volatile: bool = False                       # §3.5: per-page-random (nonce/csrf) — induction *proposes*, never drops
    opaque: bool = False                         # §3.4: LLM-granted — assert the boundary node, ignore its subtree (R5)
    assert_depth: str = "deep"                   # §3.4 scope: deep | structure | none (self == opaque); R5 subtraction ladder
    extract: bool = True                         # §3.4 scope: data-wa--extract=false → assert but don't store the subtree's values

    @property
    def stored(self) -> bool:
        return self.derive is None


@dataclass(slots=True)
class Template:
    parts: list = field(default_factory=list)    # list[str | Hole]
    page_type: str = "type-0"
    sample_count: int = 0
    confidence: float = 0.0
    url_patterns: tuple[str, ...] = ()
    meta: dict = field(default_factory=dict)     # the dissolved extraction contract (record_schema, asserts, ...)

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

    @property
    def field_asserts(self) -> dict:
        """field_name -> FieldSourceAssert-shaped dict, for every hole carrying an assert (all depths)."""
        return {h.field: h.field_assert for h in self.walk_holes() if h.field_assert}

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

    # --- persistence: the renderable artifact (§6) -----------------------
    def to_dict(self) -> dict:
        return {
            "page_type": self.page_type,
            "sample_count": self.sample_count,
            "confidence": round(self.confidence, 3),
            "url_patterns": list(self.url_patterns),
            "meta": self.meta,
            "parts": _parts_to_list(self.parts),
        }

    @staticmethod
    def from_dict(d: dict) -> "Template":
        return Template(
            parts=_parts_from_list(d.get("parts", [])),
            page_type=d.get("page_type", "type-0"),
            sample_count=int(d.get("sample_count", 0)),
            confidence=float(d.get("confidence", 0.0)),
            url_patterns=tuple(d.get("url_patterns", ())),
            meta=dict(d.get("meta") or {}),
        )


def _parts_to_list(parts: list) -> list:
    return [p if isinstance(p, str) else _hole_to_dict(p) for p in parts]


def _parts_from_list(lst: list) -> list:
    return [p if isinstance(p, str) else _hole_from_dict(p) for p in lst]


def _hole_to_dict(h: Hole) -> dict:
    out: dict = {"hole": {"field": h.field, "kind": h.kind, "content_kind": h.content_kind,
                          "presence": round(h.presence, 3)}}
    inner = out["hole"]
    if h.derive is not None:
        inner["derive"] = h.derive
    if h.embedded:
        inner["embedded"] = h.embedded
    if h.embedded_align:
        inner["embedded_align"] = h.embedded_align
    if h.field_assert:
        inner["field_assert"] = h.field_assert
    if h.volatile:
        inner["volatile"] = True
    if h.opaque:
        inner["opaque"] = True
    if h.assert_depth != "deep":
        inner["assert_depth"] = h.assert_depth
    if not h.extract:
        inner["extract"] = False
    if h.count is not None:
        inner["count"] = list(h.count)
    if h.item is not None:                            # nested item/body carry only their parts
        inner["item"] = _parts_to_list(h.item.parts)
    if h.body is not None:
        inner["body"] = _parts_to_list(h.body.parts)
    return out


def _hole_from_dict(d: dict) -> Hole:
    h = d["hole"]
    return Hole(
        field=h["field"], kind=h.get("kind", "var"), content_kind=h.get("content_kind", "atomic"),
        presence=float(h.get("presence", 1.0)),
        derive=h.get("derive"),
        embedded=h.get("embedded"),
        embedded_align=h.get("embedded_align"),
        field_assert=h.get("field_assert"),
        volatile=bool(h.get("volatile", False)),
        opaque=bool(h.get("opaque", False)),
        assert_depth=h.get("assert_depth", "deep"),
        extract=bool(h.get("extract", True)),
        count=tuple(h["count"]) if h.get("count") else None,
        item=Template(parts=_parts_from_list(h["item"])) if h.get("item") else None,
        body=Template(parts=_parts_from_list(h["body"])) if h.get("body") else None,
    )


def _hole_schema(h: Hole) -> dict:
    out: dict[str, object] = {"field": h.field, "kind": h.kind, "presence": round(h.presence, 3)}
    if h.kind == "var":
        out["content_kind"] = h.content_kind
    if h.derive is not None:
        out["derive"] = h.derive
    if h.volatile:
        out["volatile"] = True
    if h.count is not None:
        out["count"] = {"min": h.count[0], "median": h.count[1], "max": h.count[2]}
    if h.item is not None:
        out["item"] = [_hole_schema(x) for x in h.item.holes()]
    if h.body is not None:
        out["body"] = [_hole_schema(x) for x in h.body.holes()]
    return out
