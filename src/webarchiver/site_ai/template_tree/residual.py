"""Residual: byte-exact reconstruction on top of render (§4.2, D5).

``render(template, record)`` reproduces a page up to insignificant differences
(folded whitespace, stripped value edges, entity form, opaque content). The
residual is the compact delta from that rendering to the original page, so
``apply_residual(render(t, extract(t, page)), residual(...)) == page`` holds
byte-for-byte. ``residual_bytes`` is the size of that delta — a quality / "am I
going blind" signal (a rising residual on otherwise-ok pages means the template
is drifting, §3.2).

This is the correctness-first form (one diff against the rendering); folding the
residual into the single extraction pass via the offset map is a hot-path
optimization noted for later.
"""

from __future__ import annotations

from difflib import SequenceMatcher

from webarchiver.site_ai.template_tree.extract import extract
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.render import render

Residual = list[tuple[int, int, str]]      # (start, end) in the rendering → original bytes to substitute


def residual(template: Template, record: dict, page: str) -> Residual:
    rendered = render(template, record)
    return _diff(rendered, page)


def residual_for_page(template: Template, page: str) -> tuple[dict, Residual]:
    """Extract a page and compute the residual that makes the round-trip byte-exact."""
    record = extract(template, page)
    return record, residual(template, record, page)


def _diff(rendered: str, page: str) -> Residual:
    ops: Residual = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, rendered, page, autojunk=False).get_opcodes():
        if tag != "equal":
            ops.append((i1, i2, page[j1:j2]))
    return ops


def apply_residual(rendered: str, ops: Residual) -> str:
    out: list[str] = []
    pos = 0
    for i1, i2, ins in ops:
        out.append(rendered[pos:i1])
        out.append(ins)
        pos = i2
    out.append(rendered[pos:])
    return "".join(out)


def residual_bytes(ops: Residual) -> int:
    return sum(len(ins) for _, _, ins in ops)
