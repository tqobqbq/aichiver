from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


ExtractionFieldType = Literal["string", "number", "integer", "boolean", "datetime", "url", "text", "object", "array"]

PageTypeLiteral = Literal["article", "listing", "product", "discussion", "profile", "other"]


class ExtractionField(BaseModel):
    name: str
    field_type: ExtractionFieldType = "string"
    required: bool = False
    description: str | None = None
    confidence_threshold: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Minimum extraction confidence (0-1) for this field to be considered reliable.",
    )
    provenance_selector: str | None = Field(
        default=None,
        description="Optional selector or evidence path indicating where this field was extracted from.",
    )


class ExtractionSchema(BaseModel):
    record_type: str
    fields: list[ExtractionField] = Field(default_factory=list)
    key_fields: list[str] = Field(default_factory=list)
    page_type: PageTypeLiteral | None = Field(
        default=None,
        description="Page-type classification used to select this schema (Diffbot-inspired).",
    )

    @model_validator(mode="after")
    def validate_field_references(self) -> "ExtractionSchema":
        field_names: set[str] = set()
        for field in self.fields:
            name = field.name.strip()
            if not name:
                raise ValueError("field name must be non-empty")
            if name in field_names:
                raise ValueError(f"duplicate field name: {name}")
            field_names.add(name)
        for key_field in self.key_fields:
            if key_field not in field_names:
                raise ValueError(f"key field not defined in schema: {key_field}")
        return self


class ScriptValidationReport(BaseModel):
    passed: bool
    errors: list[str] = Field(default_factory=list)
    field_fill_rate: dict[str, float] = Field(default_factory=dict)
    average_fill_rate: float = 0.0


class ScriptContract(BaseModel):
    script_source: str
    record_type: str | None = None
    extraction_schema: ExtractionSchema | None = None
    key_fields: list[str] = Field(default_factory=list, description="Key fields selected by AI for this script.")
    save_only_key_information: bool = True
    include_comments_by_default: bool = True


# Backward-compatibility aliases for older names used before the script-driven refactor.
ExtractorValidationReport = ScriptValidationReport
ExtractorScriptContract = ScriptContract
