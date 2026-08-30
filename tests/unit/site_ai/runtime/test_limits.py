from __future__ import annotations

import pytest

from aichiver.site_ai.runtime.limits import (
    require_positive_int,
    require_positive_int32,
)


def test_positive_integer_contracts_keep_their_distinct_upper_bounds() -> None:
    assert require_positive_int(2**31, "capacity") == 2**31
    assert require_positive_int32(2**31 - 1, "frame limit") == 2**31 - 1
    with pytest.raises(ValueError, match=r"frame limit must be in 1\.\."):
        require_positive_int32(2**31, "frame limit")


@pytest.mark.parametrize("value", (True, 0, -1))
def test_positive_integer_contracts_reject_boolean_and_nonpositive_values(
    value: object,
) -> None:
    expected = TypeError if value is True else ValueError
    with pytest.raises(expected):
        require_positive_int(value, "capacity")
    with pytest.raises(expected):
        require_positive_int32(value, "frame limit")
