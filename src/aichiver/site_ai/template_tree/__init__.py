"""Token-diff HTML template induction, extraction, and rendering.

Multi-page token diff → one *template with holes* (real HTML, byte-faithful
FIXED). The same artifact renders forward, extracts backward, and reports drift.
See ``docs/template-tree-codec-contract-reference.md``.
"""

from aichiver.site_ai.template_tree.extract import (
    AssertResult,
    DriftItem,
    assert_extract,
    extract,
)
from aichiver.site_ai.template_tree.induce import induce
from aichiver.site_ai.template_tree.lex import Tok, tokenize
from aichiver.site_ai.template_tree.model import Hole, Template
from aichiver.site_ai.template_tree.plan import (
    Plan,
    clear_plan_cache,
    compile_codec_html,
    compile_template,
    plan_cache_info,
)
from aichiver.site_ai.template_tree.render import render

__all__ = [
    "induce",
    "tokenize",
    "Tok",
    "extract",
    "render",
    "assert_extract",
    "AssertResult",
    "DriftItem",
    "Hole",
    "Template",
    "Plan",
    "compile_codec_html",
    "compile_template",
    "plan_cache_info",
    "clear_plan_cache",
]
