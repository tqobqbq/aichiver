import pytest

from webarchiver.extract import schemas as extract_schemas
from webarchiver.extract.runtime import ExtractorRuntime
from webarchiver.extract.schemas import ExtractorScriptContract


def _schema_classes():
    extraction_field = getattr(extract_schemas, "ExtractionField", None)
    extraction_schema = getattr(extract_schemas, "ExtractionSchema", None)
    assert callable(extraction_field)
    assert callable(extraction_schema)
    return extraction_field, extraction_schema


def test_extractor_contract_uses_fill_rate() -> None:
    runtime = ExtractorRuntime()
    contract = ExtractorScriptContract(
        script_source="def extract(page):\n    return {'title': page.get('title')}\n",
        key_fields=["title", "author"],
        record_type="article",
    )
    report = runtime.validate_script_contract(
        contract,
        sample_payloads=[
            {"title": "A", "author": "Alice"},
            {"title": "B", "author": ""},
        ],
    )
    assert report.field_fill_rate["title"] == 1.0
    assert report.field_fill_rate["author"] == 0.5
    assert report.average_fill_rate > 0


def test_extraction_schema_rejects_duplicate_fields_and_unknown_key_fields() -> None:
    ExtractionField, ExtractionSchema = _schema_classes()

    with pytest.raises(ValueError, match="duplicate field name: title"):
        ExtractionSchema(
            record_type="article",
            fields=[
                ExtractionField(name="title", field_type="string"),
                ExtractionField(name="title", field_type="string"),
            ],
            key_fields=["title"],
        )

    with pytest.raises(ValueError, match="key field not defined in schema: author"):
        ExtractionSchema(
            record_type="article",
            fields=[ExtractionField(name="title", field_type="string")],
            key_fields=["author"],
        )


def test_script_contract_uses_extraction_schema_key_fields_for_fill_rate() -> None:
    ExtractionField, ExtractionSchema = _schema_classes()
    runtime = ExtractorRuntime()
    contract = ExtractorScriptContract(
        script_source="def extract(page):\n    return {'title': page.get('title')}\n",
        extraction_schema=ExtractionSchema(
            record_type="article",
            fields=[
                ExtractionField(name="title", field_type="string", required=True),
                ExtractionField(name="author", field_type="string"),
            ],
            key_fields=["title", "author"],
        ),
    )

    report = runtime.validate_script_contract(
        contract,
        sample_payloads=[
            {"title": "A", "author": "Alice"},
            {"title": "B", "author": ""},
        ],
    )

    assert report.field_fill_rate == {"title": 1.0, "author": 0.5}
    assert report.average_fill_rate == 0.75
