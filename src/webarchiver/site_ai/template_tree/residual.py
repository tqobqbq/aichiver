"""Residual: byte-exact reconstruction on top of render (§4.2, D5).

``render(template, record)`` fills template holes byte-faithfully and reproduces
a page up to insignificant differences (folded whitespace, stripped value edges,
opaque content). The
residual is the compact delta from that rendering to the original page, so
``apply_residual(render(t, extract(t, page)), residual(...)) == page`` holds
byte-for-byte. ``residual_bytes`` is the size of that delta — a quality / "am I
going blind" signal (a rising residual on otherwise-ok pages means the template
is drifting, §3.2).

``assert_extract`` now emits the production residual during its anchor scan. The
diff helpers in this module remain a narrow compatibility/self-check utility for
callers that already have an external record and need a patch against it.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher

from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import Plan
from webarchiver.site_ai.template_tree.render import RenderedSpan, render_with_spans

Residual = list[tuple[int, int, str]]      # (start, end) in the rendering → original bytes to substitute
_DECLARED_SPAN_KINDS = frozenset(
    {
        "embedded",
        "volatile",
        "opaque",
        "scope",
        "default",
        # Atomic extraction intentionally strips value-edge whitespace before
        # storing a semantic field.  The exact source spelling still belongs
        # to that known field boundary; it is not an unknown page region.
        "source_spelling",
    }
)


@dataclass(frozen=True, slots=True)
class ResidualMask:
    field: str
    kind: str
    rendered_start: int
    rendered_end: int
    page_start: int
    page_end: int

    def to_json(self) -> dict[str, object]:
        return {
            "field": self.field,
            "kind": self.kind,
            "rendered_start": self.rendered_start,
            "rendered_end": self.rendered_end,
            "page_start": self.page_start,
            "page_end": self.page_end,
        }


def residual(template: Template | Plan, record: dict, page: str) -> Residual:
    rendered, _ = render_with_spans(template, record)
    ops = _diff(rendered, page)
    validate_residual(ops, rendered_len=len(rendered))
    return ops


def residual_for_page(template: Template | Plan, page: str) -> tuple[dict, Residual]:
    """Extract a page and return the same-pass residual emitted by ``assert_extract``."""
    from webarchiver.site_ai.template_tree.extract import assert_extract

    result = assert_extract(template, page)
    return result.extracted, result.residual


def _diff(rendered: str, page: str) -> Residual:
    ops: Residual = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, rendered, page, autojunk=False).get_opcodes():
        if tag != "equal":
            ops.append((i1, i2, page[j1:j2]))
    return ops


def apply_residual(rendered: str, ops: Residual) -> str:
    validate_residual(ops, rendered_len=len(rendered))
    out: list[str] = []
    pos = 0
    for i1, i2, ins in ops:
        out.append(rendered[pos:i1])
        out.append(ins)
        pos = i2
    out.append(rendered[pos:])
    return "".join(out)


def residual_round_trip_equal(rendered: str, page: str, ops: Residual, masks: list[ResidualMask] | None = None) -> bool:
    """True when residual reconstructs the page outside declared masked regions.

    Masks carry both coordinate systems: ``rendered_*`` spans are in the template
    rendering, and ``page_*`` spans are in the original page. The masked bytes are
    intentionally ignored rather than stored as residual (§4.2).
    """
    masks = masks or []
    if not masks:
        return apply_residual(rendered, ops) == page
    ordered = validate_residual_masks(ops, masks, rendered_len=len(rendered), page_len=len(page))
    rpos = ppos = 0
    for mask in ordered:
        if not _segment_round_trip_equal(rendered, page, ops, rpos, mask.rendered_start, ppos, mask.page_start):
            return False
        rpos = mask.rendered_end
        ppos = mask.page_end
    return _segment_round_trip_equal(rendered, page, ops, rpos, len(rendered), ppos, len(page))


def _segment_round_trip_equal(
    rendered: str,
    page: str,
    ops: Residual,
    rendered_start: int,
    rendered_end: int,
    page_start: int,
    page_end: int,
) -> bool:
    segment_ops: Residual = []
    for start, end, text in ops:
        if start < rendered_start or end > rendered_end:
            continue
        segment_ops.append((start - rendered_start, end - rendered_start, text))
    return apply_residual(rendered[rendered_start:rendered_end], segment_ops) == page[page_start:page_end]


def validate_residual_masks(
    ops: Residual,
    masks: list[ResidualMask],
    *,
    rendered_len: int,
    page_len: int,
) -> list[ResidualMask]:
    validate_residual(ops, rendered_len=rendered_len)
    _validate_masks(masks, rendered_len=rendered_len, page_len=page_len)
    _validate_residual_outside_masks(ops, masks)
    return masks


def _validate_masks(masks: list[ResidualMask], *, rendered_len: int, page_len: int) -> list[ResidualMask]:
    prev_rendered = prev_page = 0
    for index, mask in enumerate(masks):
        if mask.rendered_start < prev_rendered or mask.page_start < prev_page:
            raise ValueError(f"invalid residual mask at index {index}: masks overlap or are out of order")
        if mask.rendered_end < mask.rendered_start or mask.page_end < mask.page_start:
            raise ValueError(f"invalid residual mask at index {index}: bad span")
        if mask.rendered_end > rendered_len or mask.page_end > page_len:
            raise ValueError(f"invalid residual mask at index {index}: span exceeds input length")
        prev_rendered = mask.rendered_end
        prev_page = mask.page_end
    return masks


def _validate_residual_outside_masks(ops: Residual, masks: list[ResidualMask]) -> None:
    for op_index, (start, end, _text) in enumerate(ops):
        for mask_index, mask in enumerate(masks):
            if start == end:
                if mask.rendered_start < start < mask.rendered_end:
                    raise ValueError(
                        f"invalid residual op at index {op_index}: insertion lies inside residual mask {mask_index}"
                    )
                continue
            if end > mask.rendered_start and start < mask.rendered_end:
                raise ValueError(
                    f"invalid residual op at index {op_index}: span overlaps residual mask {mask_index}"
                )


def residual_bytes(ops: Residual) -> int:
    validate_residual(ops)
    return sum(text_byte_len(ins) for _, _, ins in ops)


def residual_replaced_bytes(ops: Residual, replaced_byte_lengths: list[int] | tuple[int, ...] | None = None) -> int:
    validate_residual(ops)
    if replaced_byte_lengths is not None:
        _validate_replaced_byte_lengths(ops, replaced_byte_lengths)
        return sum(replaced_byte_lengths)
    return sum(max(0, end - start) for start, end, _ in ops)


def text_byte_len(text: str) -> int:
    """UTF-8 byte length that preserves surrogateescape fallback bytes."""
    return len(text.encode("utf-8", errors="surrogateescape"))


def residual_quality(
    ops: Residual,
    *,
    page_bytes: int,
    replaced_byte_lengths: list[int] | tuple[int, ...] | None = None,
    spans: list[RenderedSpan] | None = None,
) -> tuple[dict[str, int], dict[str, object]]:
    validate_residual(ops)
    lengths = tuple(replaced_byte_lengths) if replaced_byte_lengths is not None else tuple(max(0, end - start) for start, end, _ in ops)
    _validate_replaced_byte_lengths(ops, lengths)
    declared_indexes = _declared_op_indexes(ops, spans or [])
    declared = [op for index, op in enumerate(ops) if index in declared_indexes]
    declared_lengths = [length for index, length in enumerate(lengths) if index in declared_indexes]
    declared_bytes = residual_bytes(declared)
    declared_replaced = residual_replaced_bytes(declared, declared_lengths)
    unexplained = [op for index, op in enumerate(ops) if index not in declared_indexes]
    unexplained_lengths = [length for index, length in enumerate(lengths) if index not in declared_indexes]
    unexplained_bytes = residual_bytes(unexplained)
    unexplained_replaced = residual_replaced_bytes(unexplained, unexplained_lengths)
    inserted = declared_bytes + unexplained_bytes
    replaced = residual_replaced_bytes(ops, lengths)
    breakdown = {
        "declared_count": len(declared),
        "declared_bytes": declared_bytes,
        "declared_replaced_bytes": declared_replaced,
        "unexplained_count": len(unexplained),
        "unexplained_bytes": unexplained_bytes,
        "unexplained_replaced_bytes": unexplained_replaced,
        "replaced_bytes": replaced,
    }
    quality = {
        "residual_bytes": inserted,
        "residual_spans": len(ops),
        "residual_ratio": (inserted / page_bytes) if page_bytes else 0.0,
        "has_unexplained_residual": bool(unexplained),
    }
    return breakdown, quality


def _validate_replaced_byte_lengths(ops: Residual, replaced_byte_lengths: list[int] | tuple[int, ...]) -> None:
    if len(replaced_byte_lengths) != len(ops):
        raise ValueError("replaced_byte_lengths must align with residual ops")
    for index, value in enumerate(replaced_byte_lengths):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"invalid replaced byte length at index {index}")


def _declared_op_indexes(ops: Residual, spans: list[RenderedSpan]) -> set[int]:
    declared_spans = [s for s in spans if s.kind in _DECLARED_SPAN_KINDS]
    return {index for index, op in enumerate(ops) if _op_covered_by_any_span(op, declared_spans)}


def _op_covered_by_any_span(op: tuple[int, int, str], spans: list[RenderedSpan]) -> bool:
    start, end, _ = op
    return any(_covered_by(start, end, span.start, span.end) for span in spans)


def _covered_by(start: int, end: int, span_start: int, span_end: int) -> bool:
    if start == end:
        return span_start <= start <= span_end
    if span_start == span_end:
        return False
    return span_start <= start and end <= span_end


def validate_residual(ops: Residual, *, rendered_len: int | None = None) -> None:
    """Assert residual span algebra: ordered, non-overlapping, and range-valid."""
    prev_end = 0
    for index, op in enumerate(ops):
        if not isinstance(op, tuple) or len(op) != 3:
            raise ValueError(f"invalid residual op at index {index}: expected (start, end, text)")
        start, end, text = op
        if not isinstance(start, int) or not isinstance(end, int) or isinstance(start, bool) or isinstance(end, bool):
            raise ValueError(f"invalid residual op at index {index}: start/end must be integers")
        if start < 0 or end < start:
            raise ValueError(f"invalid residual op at index {index}: bad span [{start}, {end})")
        if start < prev_end:
            raise ValueError(f"invalid residual op at index {index}: spans overlap or are out of order")
        if rendered_len is not None and end > rendered_len:
            raise ValueError(f"invalid residual op at index {index}: span exceeds rendered length")
        if not isinstance(text, str):
            raise ValueError(f"invalid residual op at index {index}: replacement must be text")
        prev_end = end
