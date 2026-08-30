from __future__ import annotations

import pytest

from aichiver.execution_gates.gates import (
    DataTransactionFence,
    GateKey,
    GateMode,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN


def test_gate_keys_and_fence_sorting_cover_the_signed_int32_namespace() -> None:
    package_ids = (SIGNED_INT32_MIN, -1, 0, 1, SIGNED_INT32_MAX)

    assert tuple(GateKey.package_generation(value).package_id for value in package_ids) == (
        package_ids
    )
    fence = DataTransactionFence.package_write(reversed(package_ids))
    assert fence.package_modes == tuple(
        (package_id, GateMode.EXCLUSIVE) for package_id in package_ids
    )

    for package_id in (SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX):
        assert DataTransactionFence.activation(package_id).package_modes == (
            (package_id, GateMode.EXCLUSIVE),
        )
    with pytest.raises(ValueError, match="activation package id"):
        DataTransactionFence.activation(0)


@pytest.mark.parametrize(
    "package_id",
    (True, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_gate_key_rejects_non_database_package_identity(package_id: object) -> None:
    with pytest.raises(ValueError, match="package id"):
        GateKey.package_generation(package_id)  # type: ignore[arg-type]
