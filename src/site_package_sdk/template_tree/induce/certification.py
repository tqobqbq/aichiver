"""Candidate ordering and lossless, round-trip certification gates."""

from __future__ import annotations

from site_package_sdk.template_tree.codec import to_codec_html
from site_package_sdk.template_tree.extract import assert_extract
from site_package_sdk.template_tree.lex import Tok
from site_package_sdk.template_tree.model import Template
from site_package_sdk.template_tree.plan import compile_codec_html, compile_template
from site_package_sdk.template_tree.render import render
from site_package_sdk.template_tree.residual import residual_round_trip_equal

def _unique_templates(templates: list[Template]) -> list[Template]:
    out: list[Template] = []
    for template in templates:
        if template not in out:
            out.append(template)
    return out


def _hybrid_candidate_key(template: Template) -> tuple[int, int, int]:
    holes = list(template.walk_holes())
    return (
        _template_literal_bytes(template),
        -sum(hole.kind == "var" and hole.content_kind == "rich_html" for hole in holes),
        -len(holes),
    )


def _template_literal_bytes(template: Template) -> int:
    total = 0
    for part in template.parts:
        if isinstance(part, str):
            total += len(part.encode("utf-8", errors="surrogateescape"))
        else:
            total += sum(_template_literal_bytes(child) for child in part.subtemplates())
    return total


def _candidate_is_self_consistent(template: Template, pages: list[list[Tok]]) -> bool:
    try:
        raw_plan = compile_template(template)
        serialized_plan = compile_codec_html(to_codec_html(template), cache=False)
    except ValueError:
        return False
    for page in pages:
        html = "".join(tok.raw for tok in page)
        if (
            assert_extract(raw_plan, html).status != "ok"
            or assert_extract(serialized_plan, html).status != "ok"
        ):
            return False
    return True


def _candidate_is_lossless(template: Template, pages: list[list[Tok]]) -> bool:
    try:
        raw_plan = compile_template(template)
        serialized_plan = compile_codec_html(to_codec_html(template), cache=False)
    except ValueError:
        return False
    for page in pages:
        html = "".join(token.raw for token in page)
        if assert_extract(raw_plan, html).status != "ok":
            return False
        result = assert_extract(serialized_plan, html)
        if result.status != "ok" or not residual_round_trip_equal(
            render(serialized_plan, result.extracted),
            html,
            result.residual,
            result.masks,
        ):
            return False
    return True


def _candidate_round_trips(template: Template, pages: list[list[Tok]]) -> bool:
    try:
        plan = compile_codec_html(to_codec_html(template), cache=False)
    except ValueError:
        return False
    for page in pages:
        html = "".join(token.raw for token in page)
        result = assert_extract(plan, html)
        if result.status != "ok" or not residual_round_trip_equal(
            render(plan, result.extracted),
            html,
            result.residual,
            result.masks,
        ):
            return False
    return True
