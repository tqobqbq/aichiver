from __future__ import annotations

import pytest
from pydantic import ValidationError

from aichiver.authoring.generation.terminal import (
    ControlEnvelope,
    DiscoveryEnvelope,
    control_envelope_schema,
    discovery_envelope_schema,
)


def test_authoring_terminal_protocol_is_exact_submit_or_refuse() -> None:
    schema = control_envelope_schema()

    assert schema["properties"]["action"]["enum"] == ["submit", "refuse"]
    assert schema["required"] == ["action", "reason"]
    assert schema["additionalProperties"] is False
    assert ControlEnvelope.model_validate({"action": "submit", "reason": " ready "}).reason == "ready"

    wire = {"action": "submit", "reason": "ready"}
    for invalid in (
        {**wire, "action": "finish"},
        {**wire, "payload_json": "{}"},
        {**wire, "reason": "  "},
        {**wire, "reason": 7},
        ["submit", "ready"],
    ):
        with pytest.raises(ValidationError):
            ControlEnvelope.model_validate(invalid)


def test_discovery_terminal_protocol_is_exact_generate_or_skip() -> None:
    assert discovery_envelope_schema()["properties"]["action"]["enum"] == ["generate", "skip"]
    for wire in ({"action": "generate", "reason": "create"}, {"action": "skip", "reason": "none"}):
        assert DiscoveryEnvelope.model_validate(wire) == DiscoveryEnvelope(**wire)
    with pytest.raises(ValidationError):
        DiscoveryEnvelope.model_validate({"action": "submit", "reason": "create"})
