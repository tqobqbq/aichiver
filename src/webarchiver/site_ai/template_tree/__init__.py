"""G3 template-wrapper engine — token-diff HTML wrapper induction.

Multi-page token diff → one *template with holes* (real HTML, byte-faithful
FIXED). The same artifact renders forward, extracts backward, and is the drift
contract + record schema. See docs/g3-template-wrapper-render-extraction-design.md.
"""

from webarchiver.site_ai.template_tree.assertions import (
    AssertResult,
    DriftItem,
    LOW_CONFIDENCE,
    assert_page,
)
from webarchiver.site_ai.template_tree.extract import extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.labels import apply_labels
from webarchiver.site_ai.template_tree.lex import Tok, tokenize
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.render import render

__all__ = [
    "induce",
    "tokenize",
    "Tok",
    "extract",
    "render",
    "apply_labels",
    "assert_page",
    "AssertResult",
    "DriftItem",
    "LOW_CONFIDENCE",
    "Hole",
    "Template",
]
