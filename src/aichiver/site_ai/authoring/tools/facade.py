"""Audited execution facade over the owned authoring tool implementations."""

from __future__ import annotations

import aichiver.site_ai.authoring.generation.guide as _guide
import aichiver.site_ai.authoring.tools.context as _context
import aichiver.site_ai.authoring.tools.dispatch as _dispatch
import aichiver.site_ai.authoring.tools.error_projection as _error_projection
import aichiver.site_ai.authoring.tools.model_visibility as _model_visibility
import aichiver.site_ai.authoring.tools.phase_policy as _phase_policy


def build_site_ai_tool_executor(
    context: _context.SiteAiToolContext | None,
) -> _context.ToolExecutor | None:
    if context is None:
        return None
    _context.prepare_tool_context(context)
    phase = getattr(context, "phase", None)
    visibility = _model_visibility.capture_model_visibility_context(context)

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        if not visibility.scan_ready:
            raw_payload: dict[str, object] = {
                "status": "error",
                "error": "model_visibility_scan_unavailable",
            }
        elif name not in _phase_policy.SITE_AI_TOOL_NAMES:
            raw_payload = {"status": "error", "error": "unknown_tool", "tool": name}
        elif not _phase_policy.tool_available_in_phase(name, phase):
            raw_payload = _phase_policy.phase_blocked_error(phase, name)
        elif (
            name == "read_generation_guide"
            and (
                guide_error := _phase_policy.generation_guide_phase_error(
                    _guide.canonical_generation_guide_topic(
                        str(arguments.get("topic") or "index")
                    ),
                    phase,
                )
            )
            is not None
        ):
            raw_payload = guide_error
        else:
            try:
                raw_payload = _dispatch.invoke_site_ai_tool(context, name, arguments)
            except Exception as exc:
                raw_payload = _error_projection.model_safe_exception_payload(exc)

        try:
            payload = _error_projection.scrub_model_error_payload(raw_payload)
            return _model_visibility.project_model_visible_payload(
                context,
                visibility,
                name=name,
                payload=payload,
            )
        except Exception:
            return {
                "status": "error",
                "error": "model_visibility_audit_unavailable",
            }

    return execute


__all__ = ["build_site_ai_tool_executor"]
