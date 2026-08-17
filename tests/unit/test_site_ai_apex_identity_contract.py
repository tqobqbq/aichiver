from __future__ import annotations

from pathlib import Path
import re

import pytest

from webarchiver.site_ai.agent_prompts import build_autonomous_prompt
from webarchiver.site_ai.invocation_child import _apex_identity
from webarchiver.site_ai.lifecycle_executor import _optional_apex_domain_id


@pytest.mark.parametrize("value", (-(1 << 31), -1, 0, 1, (1 << 31) - 1))
def test_apex_identity_is_a_signed_database_integer_not_a_positive_sequence_rule(
    value: int,
) -> None:
    prompt = build_autonomous_prompt(
        apex_hostname="example.test",
        apex_domain_id=value,
    )

    assert f'"apex_id":{value}' in prompt
    assert _apex_identity(value, "example.test") == (value, "example.test")
    assert _optional_apex_domain_id(value) == value


def test_core_does_not_treat_apex_identity_as_a_positive_sequence_number() -> None:
    comparisons = re.compile(
        r"apex_domain_id[^\n]*(?:<=\s*0|<\s*1|>\s*0|>=\s*1)|"
        r"apex_id[^\n]*(?:<=\s*0|<\s*1|>\s*0|>=\s*1)"
    )
    hits: list[str] = []
    for path in Path("src/webarchiver/site_ai").rglob("*.py"):
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(),
            start=1,
        ):
            if comparisons.search(line):
                hits.append(f"{path}:{line_number}:{line.strip()}")
    assert hits == []


@pytest.mark.parametrize("value", (True, False, -(1 << 31) - 1, 1 << 31, "1"))
def test_apex_identity_rejects_only_invalid_wire_integer_shapes(value: object) -> None:
    with pytest.raises((ValueError, RuntimeError)):
        build_autonomous_prompt(
            apex_hostname="example.test",
            apex_domain_id=value,  # type: ignore[arg-type]
        )
    with pytest.raises(RuntimeError):
        _apex_identity(value, "example.test")
    with pytest.raises(ValueError):
        _optional_apex_domain_id(value)
