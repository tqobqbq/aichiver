from __future__ import annotations

from collections.abc import Mapping
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.protocol.results import (
    ActivationPrepareCommitted,
    PeriodicResult,
    ValidationRolledBack,
)
from aichiver.site_ai.runtime.package_registry import LivePackageUnavailable
from aichiver.site_ai.runtime.protocol.services import (
    OperationServices,
    ServicesFactory,
)
from aichiver.site_ai.runtime.settlement.errors import (
    OperationSelectionConflict,
    TransactionOutcomeUnknown,
)
from aichiver.site_ai.runtime.settlement.frontend import require_render_binding
from aichiver.site_ai.runtime.settlement.periodic import require_periodic_binding
from aichiver.site_ai.runtime.settlement.process_url import require_process_binding
from aichiver.site_ai.runtime.settlement.transactions import (
    commit_root,
    record_failure,
    require_none,
    rollback_root,
)
from aichiver.site_ai.runtime.validation import (
    invoke_activation_prepare,
    invoke_frontend_action,
    invoke_periodic,
    invoke_process_url,
    invoke_render,
    invoke_validation,
    require_frontend_action_result,
    require_process_result,
    require_render_result,
)


def dispatch_envelope(
    value: Mapping[str, object],
    *,
    services_factory: ServicesFactory,
) -> dict[str, object]:
    """Decode and run exactly one strict operation envelope.

    The caller owns composition and must inject one operation-local factory.
    """

    envelope = decode_operation_envelope(value)
    services = services_factory(envelope)
    if type(services) is not OperationServices:
        raise TypeError("operation services factory returned the wrong type")
    primary_failure: BaseException | None = None
    result: dict[str, object] | None = None
    try:
        result = dispatch_operation(envelope, services)
    except BaseException as failure:
        primary_failure = failure
        raise
    finally:
        try:
            services.close()
        except BaseException as close_failure:
            if primary_failure is not None:
                primary_failure.add_note(
                    f"operation resource cleanup also failed: {close_failure}"
                )
            elif result is None:
                raise
            # A known COMMIT/ROLLBACK outcome is not made indeterminate by a
            # later convenience-client close failure. child_main will os._exit.
    if result is None:
        raise RuntimeError("operation dispatcher produced no result")
    return result


def dispatch_operation(
    envelope: OperationEnvelope,
    services: OperationServices,
) -> dict[str, object]:
    if type(envelope) is not OperationEnvelope:
        raise TypeError("envelope must be OperationEnvelope")
    if type(services) is not OperationServices:
        raise TypeError("services must be OperationServices")
    operation = envelope.request
    if type(operation) is ProcessUrlOperation:
        return _dispatch_process_url(operation, services)
    if type(operation) is RenderOperation:
        return _dispatch_render(operation, services)
    if type(operation) is ValidationOperation:
        return _dispatch_validation(operation, services)
    if type(operation) is ActivationPrepareOperation:
        return _dispatch_activation_prepare(operation, services)
    if type(operation) is PeriodicOperation:
        return _dispatch_periodic(operation, services)
    if type(operation) is FrontendActionOperation:
        return _dispatch_frontend_action(operation, services)
    raise TypeError("unsupported operation type")


def _dispatch_process_url(
    operation: ProcessUrlOperation,
    services: OperationServices,
) -> dict[str, object]:
    try:
        loader = _method(services.settlements, "load_process_url")
        binding = require_process_binding(loader(operation), operation)
    except BaseException:
        rollback_root(services.session, "process_url")
        raise

    try:
        package_result = invoke_process_url(
            services.registry,
            services.contexts,
            binding,
        )
        result = require_process_result(package_result)
        encoded = encode_operation_result(result)
    except LivePackageUnavailable as unavailable:
        rollback_root(services.session, "process_url")
        raise OperationSelectionConflict(
            "live process package stopped admitting new operations"
        ) from unavailable
    except BaseException as package_failure:
        rollback_root(services.session, "process_url")
        record_failure(
            operation="process_url",
            callback=_method(services.settlements, "record_process_url_failure"),
            selection=operation,
            failure=package_failure,
        )
        raise

    if result.outcome == "deferred":
        rollback_root(services.session, "process_url")
        deferred_settlement = _method(
            services.settlements,
            "record_deferred_fetch_failure",
        )(operation)
        require_none(
            deferred_settlement,
            "record_deferred_fetch_failure",
        )
        return encoded

    try:
        settlement = _method(services.settlements, "settle_process_url")(
            operation,
            result,
        )
        require_none(settlement, "settle_process_url")
    except OperationSelectionConflict:
        rollback_root(services.session, "process_url")
        raise
    except BaseException as platform_failure:
        rollback_root(services.session, "process_url")
        record_failure(
            operation="process_url",
            callback=_method(services.settlements, "record_process_url_failure"),
            selection=operation,
            failure=platform_failure,
        )
        raise
    try:
        commit_root(services.session, "process_url")
    except TransactionOutcomeUnknown:
        raise
    except BaseException as commit_failure:
        record_failure(
            operation="process_url",
            callback=_method(services.settlements, "record_process_url_failure"),
            selection=operation,
            failure=commit_failure,
        )
        raise
    return encoded


def _dispatch_render(
    operation: RenderOperation,
    services: OperationServices,
) -> dict[str, object]:
    try:
        binding = require_render_binding(
            _method(services.settlements, "load_render")(operation)
        )
        package_result = invoke_render(
            services.registry,
            services.contexts,
            operation,
            binding,
        )
        result = require_render_result(
            package_result,
            body_max_bytes=services.render_result_max_bytes,
        )
        encoded = encode_operation_result(result)
    except BaseException:
        rollback_root(services.session, "render")
        raise
    rollback_root(services.session, "render")
    return encoded


def _dispatch_validation(
    operation: ValidationOperation,
    services: OperationServices,
) -> dict[str, object]:
    # The marker is encoded before package execution too; no post-rollback
    # serialization failure can turn successful validation into ambiguity.
    encoded = encode_operation_result(ValidationRolledBack())
    try:
        invoke_validation(
            services.registry,
            services.contexts,
            services.snapshots,
            operation,
        )
    except BaseException:
        rollback_root(services.session, "validation")
        raise
    rollback_root(services.session, "validation")
    return encoded


def _dispatch_activation_prepare(
    operation: ActivationPrepareOperation,
    services: OperationServices,
) -> dict[str, object]:
    encoded = encode_operation_result(ActivationPrepareCommitted())
    try:
        invoke_activation_prepare(
            services.registry,
            services.contexts,
            services.snapshots,
            operation,
        )
        settlement = _method(
            services.settlements,
            "settle_activation_prepare",
        )(operation)
        require_none(settlement, "settle_activation_prepare")
    except BaseException:
        rollback_root(services.session, "activation_prepare")
        raise
    commit_root(services.session, "activation_prepare")
    return encoded


def _dispatch_periodic(
    operation: PeriodicOperation,
    services: OperationServices,
) -> dict[str, object]:
    try:
        binding = require_periodic_binding(
            _method(services.settlements, "load_periodic")(operation),
            operation,
        )
    except BaseException:
        rollback_root(services.session, "periodic")
        raise
    if binding is None:
        encoded = encode_operation_result(PeriodicResult("stale"))
        rollback_root(services.session, "periodic")
        return encoded

    try:
        invoke_periodic(
            services.registry,
            services.contexts,
            operation,
            binding,
        )
        encoded = encode_operation_result(PeriodicResult("committed"))
    except LivePackageUnavailable:
        encoded = encode_operation_result(PeriodicResult("stale"))
        rollback_root(services.session, "periodic")
        return encoded
    except BaseException as package_failure:
        rollback_root(services.session, "periodic")
        record_failure(
            operation="periodic",
            callback=_method(services.settlements, "record_periodic_failure"),
            selection=operation,
            failure=package_failure,
        )
        raise

    try:
        settlement = _method(services.settlements, "settle_periodic")(operation)
        require_none(settlement, "settle_periodic")
    except OperationSelectionConflict:
        rollback_root(services.session, "periodic")
        raise
    except BaseException as platform_failure:
        rollback_root(services.session, "periodic")
        record_failure(
            operation="periodic",
            callback=_method(services.settlements, "record_periodic_failure"),
            selection=operation,
            failure=platform_failure,
        )
        raise
    try:
        commit_root(services.session, "periodic")
    except TransactionOutcomeUnknown:
        raise
    except BaseException as commit_failure:
        record_failure(
            operation="periodic",
            callback=_method(services.settlements, "record_periodic_failure"),
            selection=operation,
            failure=commit_failure,
        )
        raise
    return encoded


def _dispatch_frontend_action(
    operation: FrontendActionOperation,
    services: OperationServices,
) -> dict[str, object]:
    try:
        package_result = invoke_frontend_action(
            services.registry,
            services.contexts,
            services.snapshots,
            operation,
        )
        result = require_frontend_action_result(
            package_result,
            json_max_bytes=services.frontend_json_max_bytes,
        )
        encoded = encode_operation_result(result)
    except BaseException:
        rollback_root(services.session, "frontend_action")
        raise
    commit_root(services.session, "frontend_action")
    return encoded


def _method(owner: object, name: str):
    value = getattr(owner, name, None)
    if not callable(value):
        raise TypeError(f"operation service must define {name}()")
    return value


__all__ = [
    "dispatch_envelope",
    "dispatch_operation",
]
