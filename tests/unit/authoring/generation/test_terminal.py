from __future__ import annotations

import pytest
from jsonschema import ValidationError as SchemaValidationError, validate
from pydantic import ValidationError

from aichiver.authoring.generation.terminal import (
    ControlEnvelope,
    ConversationEnvelope,
    DiscoveryEnvelope,
    RuntimeRepairEnvelope,
)


def _strict(schema: dict) -> None:
    """Every property is required, as strict structured-output providers demand."""
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == sorted(schema["properties"])


def test_authoring_terminal_protocol_is_exact_submit_or_refuse() -> None:
    schema = ControlEnvelope.model_json_schema()

    _strict(schema)
    assert schema["properties"]["action"]["enum"] == ["submit", "refuse"]
    wire = {"action": "submit", "reason": "ready", "bind_apexes": ["pximg.net"]}
    assert ControlEnvelope.model_validate(wire).bind_apexes == ["pximg.net"]
    validate(wire, schema)
    for invalid in (
        {**wire, "action": "finish"},
        {**wire, "payload_json": "{}"},
        {**wire, "reason": "  "},
        {**wire, "reason": 7},
        {"action": "submit", "reason": "ready"},
        ["submit", "ready"],
    ):
        with pytest.raises(ValidationError):
            ControlEnvelope.model_validate(invalid)
        with pytest.raises(SchemaValidationError):
            validate(invalid, schema)
    # The schema cannot relate fields; the model rejects bindings without a submission.
    with pytest.raises(ValidationError, match="only submit"):
        ControlEnvelope.model_validate({**wire, "action": "refuse"})


@pytest.mark.parametrize("wire", [
    {"action": "create", "package_id": None, "apex_id": None, "reason": "subject pages, no related package"},
    {"action": "reuse", "package_id": -17, "apex_id": None, "reason": "same works as package -17"},
    {"action": "wait", "package_id": None, "apex_id": -3, "reason": "media host of apex -3"},
    {"action": "skip", "package_id": None, "apex_id": None, "reason": "login wall blocks every path"},
    {"action": "blacklist", "package_id": None, "apex_id": None, "reason": "ad network, no subject"},
])
def test_discovery_terminal_states_every_decision_with_its_evidence(wire) -> None:
    _strict(DiscoveryEnvelope.model_json_schema())
    assert DiscoveryEnvelope.model_validate(wire) == DiscoveryEnvelope(**wire)
    validate(wire, DiscoveryEnvelope.model_json_schema())


@pytest.mark.parametrize("wire", [
    {"action": "reuse", "package_id": None, "apex_id": None, "reason": "r"},
    {"action": "create", "package_id": 5, "apex_id": None, "reason": "r"},
    {"action": "wait", "package_id": None, "apex_id": None, "reason": "r"},
    {"action": "skip", "package_id": None, "apex_id": 3, "reason": "r"},
    {"action": "generate", "package_id": None, "apex_id": None, "reason": "create"},
    {"action": "skip", "package_id": None, "apex_id": None, "reason": " "},
])
def test_discovery_terminal_rejects_targets_that_do_not_match_the_action(wire) -> None:
    with pytest.raises(ValidationError):
        DiscoveryEnvelope.model_validate(wire)


def test_resume_is_only_in_runtime_diagnosis_and_requires_a_reason() -> None:
    wire = {"action": "resume", "reason": "Temporary outage; original rule remains valid.", "bind_apexes": []}
    assert RuntimeRepairEnvelope.model_validate(wire).action == "resume"
    validate(wire, RuntimeRepairEnvelope.model_json_schema())
    with pytest.raises(ValidationError):
        ControlEnvelope.model_validate(wire)
    with pytest.raises(SchemaValidationError):
        validate(wire, ControlEnvelope.model_json_schema())
    for invalid in ({**wire, "reason": "  "}, {**wire, "skip_validation": True}):
        with pytest.raises(SchemaValidationError):
            validate(invalid, RuntimeRepairEnvelope.model_json_schema())
    with pytest.raises(ValidationError, match="only submit"):
        RuntimeRepairEnvelope.model_validate({**wire, "bind_apexes": ["example.org"]})


def test_answer_is_only_a_human_conversation_result_without_bindings() -> None:
    wire = {"action": "answer", "reason": "The current parser stops when the next link is absent.", "bind_apexes": []}
    _strict(ConversationEnvelope.model_json_schema())
    assert ConversationEnvelope.model_validate(wire).action == "answer"
    validate(wire, ConversationEnvelope.model_json_schema())
    for model in (ControlEnvelope, RuntimeRepairEnvelope):
        with pytest.raises(ValidationError):
            model.model_validate(wire)
    with pytest.raises(ValidationError, match="only submit"):
        ConversationEnvelope.model_validate({**wire, "bind_apexes": ["example.org"]})
