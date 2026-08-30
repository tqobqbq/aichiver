from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from aichiver.site_ai.authoring.agents.terminal import (
    ControlEnvelope,
    DiscoveryEnvelope,
    control_envelope_schema,
    discovery_envelope_schema,
    parse_control_envelope_json,
    parse_discovery_envelope_json,
)


def test_authoring_terminal_protocol_is_exact_submit_or_refuse() -> None:
    schema = control_envelope_schema()

    assert schema["properties"]["action"]["enum"] == ["submit", "refuse"]
    assert schema["required"] == ["action", "reason"]
    assert schema["additionalProperties"] is False
    wire = {"action": "submit", "reason": "ready"}
    assert parse_control_envelope_json(json.dumps(wire)) == ControlEnvelope(**wire)

    for invalid in (
        {**wire, "action": "finish"},
        {**wire, "payload_json": "{}"},
        {**wire, "phase": "authoring"},
        {**wire, "reason": "  "},
        {**wire, "reason": 7},
    ):
        with pytest.raises((ValueError, ValidationError)):
            parse_control_envelope_json(json.dumps(invalid))


def test_discovery_terminal_protocol_is_exact_generate_or_skip() -> None:
    schema = discovery_envelope_schema()

    assert schema["properties"]["action"]["enum"] == ["generate", "skip"]
    generate = {"action": "generate", "reason": "new target"}
    skip = {"action": "skip", "reason": "no target"}
    assert parse_discovery_envelope_json(json.dumps(generate)) == DiscoveryEnvelope(
        **generate
    )
    assert parse_discovery_envelope_json(json.dumps(skip)) == DiscoveryEnvelope(**skip)


@pytest.mark.parametrize(
    "payload",
    (
        '{"action":"submit","action":"refuse","reason":"ambiguous"}',
        '["submit", "ready"]',
    ),
)
def test_terminal_protocol_rejects_non_exact_json(payload: str) -> None:
    with pytest.raises((ValueError, ValidationError)):
        parse_control_envelope_json(payload)
