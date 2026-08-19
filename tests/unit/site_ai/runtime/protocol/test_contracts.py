from __future__ import annotations

from aichiver.site_ai.runtime.protocol.contracts import (
    OperationCodecError,
    OperationKind,
)


def test_operation_kind_wire_vocabulary_is_frozen() -> None:
    assert tuple(kind.value for kind in OperationKind) == (
        "process_url",
        "render",
        "validation",
        "activation_prepare",
        "periodic",
        "frontend_action",
    )


def test_codec_error_is_a_value_error() -> None:
    assert issubclass(OperationCodecError, ValueError)
