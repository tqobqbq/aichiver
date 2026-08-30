from __future__ import annotations

import pytest

from aichiver.strict_json import strict_json_loads


def test_strict_json_loads_accepts_standard_json() -> None:
    assert strict_json_loads(b'{"value":[true,null,1.5]}') == {
        "value": [True, None, 1.5]
    }


@pytest.mark.parametrize(
    "payload",
    [
        b'{"key":1,"key":2}',
        b'{"nested":{"key":1,"key":2}}',
    ],
)
def test_strict_json_loads_rejects_duplicate_keys(payload: bytes) -> None:
    with pytest.raises(ValueError, match="duplicate JSON object key: key"):
        strict_json_loads(payload)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_strict_json_loads_rejects_non_finite_numbers(constant: str) -> None:
    with pytest.raises(ValueError, match="non-finite JSON value"):
        strict_json_loads(f'{{"value":{constant}}}')
