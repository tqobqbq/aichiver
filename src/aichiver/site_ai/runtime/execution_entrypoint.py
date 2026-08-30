from __future__ import annotations

from collections.abc import Mapping

from site_package_sdk import ProcessUrlResult

from aichiver.site_ai.runtime.dispatch import dispatch_envelope
from aichiver.site_ai.runtime.private_result import encode_private_process_result
from aichiver.site_ai.runtime.protocol.codec import decode_operation_result
from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    ProcessUrlOperation,
)
from aichiver.site_ai.runtime.protocol.services import OperationServices


def dispatch_execution_envelope(
    value: Mapping[str, object],
    *,
    operation_runtime: object,
) -> dict[str, object]:
    """Run one accepted-package operation through the execution graph."""

    build_services = getattr(operation_runtime, "services", None)
    if not callable(build_services):
        raise TypeError("operation_runtime must define services(envelope)")
    captured: dict[str, object] = {}

    def services(envelope: OperationEnvelope) -> OperationServices:
        operation_services = build_services(envelope)
        if type(operation_services) is not OperationServices:
            raise TypeError("operation runtime returned invalid services")
        captured["operation"] = envelope.request
        captured["services"] = operation_services
        return operation_services

    public_result = dispatch_envelope(value, services_factory=services)
    if type(captured.get("operation")) is not ProcessUrlOperation:
        return public_result
    decoded = decode_operation_result(
        public_result,
        expected_operation=OperationKind.PROCESS_URL,
    )
    if type(decoded) is not ProcessUrlResult:
        raise TypeError("process dispatch returned the wrong public result")
    operation_services = captured.get("services")
    if type(operation_services) is not OperationServices:
        raise RuntimeError("process dispatch lost its operation services")
    urls = operation_services.contexts.dependencies.urls
    return _encode_process_receipt(public_result, decoded, urls)


def _encode_process_receipt(
    public_result: dict[str, object],
    result: ProcessUrlResult,
    urls: object,
) -> dict[str, object]:
    """Drain bounded sidecars after dispatch established the root outcome."""

    take_feedbacks = getattr(urls, "take_selected_feedbacks", None)
    take_summaries = getattr(urls, "take_discovery_summaries", None)
    take_page_reward = getattr(urls, "take_page_reward_observation", None)
    if not callable(take_feedbacks):
        raise TypeError("process URL context cannot drain private feedback")
    if not callable(take_summaries):
        raise TypeError("process URL context cannot drain discovery summaries")
    if not callable(take_page_reward):
        raise TypeError("process URL context cannot drain page reward")
    summaries_complete = getattr(urls, "discovery_summaries_complete", None)
    if type(summaries_complete) is not bool:
        raise TypeError("discovery summary completeness must be a boolean")
    known_commit = result.outcome != "deferred"
    feedbacks = take_feedbacks()
    summaries = take_summaries()
    page_reward_observation = take_page_reward(
        public_page_reward=result.page_reward,
    )
    if type(feedbacks) is not tuple:
        raise TypeError("private feedback drain must return a tuple")
    if type(summaries) is not tuple:
        raise TypeError("private summary drain must return a tuple")
    return encode_private_process_result(
        public_result,
        known_commit=known_commit,
        discoveries=feedbacks if known_commit else (),
        summaries=summaries if known_commit else (),
        summaries_complete=summaries_complete if known_commit else True,
        page_reward_observation=(
            page_reward_observation
            if known_commit and result.outcome == "completed"
            else None
        ),
    )


__all__ = ["dispatch_execution_envelope"]
