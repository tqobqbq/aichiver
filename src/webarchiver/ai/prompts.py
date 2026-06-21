from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class PromptVersion:
    key: str
    version: str
    stage: str
    instructions: str
    schema_name: str
    response_schema: dict[str, Any]

    def metadata(self) -> dict[str, object]:
        return {
            "key": self.key,
            "version": self.version,
            "stage": self.stage,
            "schema_name": self.schema_name,
            "instructions": self.instructions,
            "response_schema": self.response_schema,
        }


SITE_AI_PRODUCTION_REVIEW_PROMPT = PromptVersion(
    key="webarchiver.siteai_production_review",
    version="2026-06-10.1",
    stage="site_ai_production_review",
    instructions=(
        "Review a production site AI crawler from compressed records, routed codec contracts, failure, change_plan, "
        "notes-hash and Git evidence. Return JSON only. Do not request or assume raw HTML. Choose decision "
        "continue, freeze_and_rewrite, request_human_review, or update_notes. Use freeze_and_rewrite for route, "
        "structure, record, render, or data-quality failures that can corrupt production records."
    ),
    schema_name="webarchiver_site_ai_production_review",
    response_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["decision", "reason", "note"],
        "properties": {
            "decision": {
                "type": "string",
                "enum": ["continue", "freeze_and_rewrite", "request_human_review", "update_notes"],
            },
            "reason": {"type": "string"},
            "note": {"type": "string"},
        },
    },
)
