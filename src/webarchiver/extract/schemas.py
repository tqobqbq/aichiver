from __future__ import annotations

from pydantic import BaseModel, Field


class ScriptValidationReport(BaseModel):
    passed: bool
    errors: list[str] = Field(default_factory=list)
    field_fill_rate: dict[str, float] = Field(default_factory=dict)
    average_fill_rate: float = 0.0


class ScriptContract(BaseModel):
    script_source: str
    key_fields: list[str] = Field(default_factory=list, description="Key fields selected by AI for this script.")
    save_only_key_information: bool = True
    include_comments_by_default: bool = True


# Backward-compatibility aliases for older names used before the script-driven refactor.
ExtractorValidationReport = ScriptValidationReport
ExtractorScriptContract = ScriptContract
