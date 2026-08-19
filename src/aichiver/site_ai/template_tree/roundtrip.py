"""High-level extract/render/residual round-trip operations."""

from __future__ import annotations

from aichiver.site_ai.template_tree.extract import assert_extract
from aichiver.site_ai.template_tree.model import Template
from aichiver.site_ai.template_tree.plan import Plan
from aichiver.site_ai.template_tree.residual import Residual


def residual_for_page(
    template: Template | Plan,
    page: str,
) -> tuple[dict, Residual]:
    """Return extraction and the residual emitted by the same anchor scan."""

    result = assert_extract(template, page)
    return result.extracted, result.residual


__all__ = ["residual_for_page"]

