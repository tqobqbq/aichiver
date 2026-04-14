from __future__ import annotations

from webarchiver.extract.schemas import ScriptContract, ScriptValidationReport
from webarchiver.extract.validator import validate_extractor_source


class ScriptValidationRuntime:
    def validate_source(self, source: str) -> list[str]:
        return validate_extractor_source(source)

    def validate_script_contract(self, contract: ScriptContract, sample_payloads: list[dict]) -> ScriptValidationReport:
        errors = self.validate_source(contract.script_source)
        fill_rates: dict[str, float] = {}
        if contract.key_fields and sample_payloads:
            for field in contract.key_fields:
                populated = sum(1 for payload in sample_payloads if payload.get(field) not in (None, "", [], {}))
                fill_rates[field] = populated / len(sample_payloads)
        average_fill_rate = sum(fill_rates.values()) / len(fill_rates) if fill_rates else 0.0
        passed = not errors and (not fill_rates or average_fill_rate >= 0.6)
        return ScriptValidationReport(
            passed=passed,
            errors=errors,
            field_fill_rate=fill_rates,
            average_fill_rate=average_fill_rate,
        )


# Backward-compatibility alias for old test and call sites during transition.
ExtractorRuntime = ScriptValidationRuntime
