"""Assemble the provider-agnostic ``generate_spec`` result from a validated spec.

Both the HTTP Responses provider and the local CLI-agent provider obtain a raw
``GeneratedSpecV1`` payload by different transports, then share this assembly so
the downstream workflow sees an identical result shape.
"""

from __future__ import annotations

from typing import Any

from webarchiver.ai.generated_spec import GeneratedSpecV1, compile_generated_spec_to_script_plan
from webarchiver.ai.prompts import GENERATED_SPEC_PROMPT


def build_generated_spec_result(
    spec: GeneratedSpecV1,
    *,
    provider: str,
    model: str,
    profile: dict[str, Any],
    lineage: dict[str, Any],
    ai_call: dict[str, Any] | None,
) -> dict[str, Any]:
    generated_spec = spec.model_dump(mode="json", exclude_none=True)
    result: dict[str, Any] = {
        "provider": provider,
        "stage": "generate_spec",
        "model": model,
        "status": "generated_spec",
        "profile": profile,
        "generated_spec": generated_spec,
        "review_summary": spec.review_summary(),
        "comparable_spec": spec.comparable_dict(),
        "ai_call": ai_call,
        "lineage": lineage,
        "prompt": GENERATED_SPEC_PROMPT.metadata(),
    }
    if spec.decision == "refuse_generation":
        result["status"] = "refused"
        result["refusal"] = {
            "reason": spec.refusal_reason,
            "recommended_action": spec.recommended_action,
        }
        return result
    result["compiled_script_plan"] = compile_generated_spec_to_script_plan(spec)
    return result
