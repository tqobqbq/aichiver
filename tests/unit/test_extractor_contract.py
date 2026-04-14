from webarchiver.extract.runtime import ExtractorRuntime
from webarchiver.extract.schemas import ExtractorScriptContract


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
