from __future__ import annotations

from collections.abc import Mapping
import json
from typing import Protocol

from site_package_sdk import (
    FrontendActionResult,
    ProcessUrlResult,
    RenderResult,
)

from aichiver.site_ai.runtime.context.factory import DirectContextFactory
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    PeriodicOperation,
    RenderOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.package_registry import (
    PackageContractError,
    PackageRegistry,
    PackageSnapshot,
)
from aichiver.site_ai.runtime.settlement.models import (
    PeriodicBinding,
    ProcessUrlBinding,
    RenderBinding,
)


class PackageReturnContractError(PackageContractError, TypeError):
    pass


class ExactSnapshotResolver(Protocol):
    """Resolve operation-frozen source identities without consulting current()."""

    def validation(self, operation: ValidationOperation) -> PackageSnapshot: ...

    def activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> PackageSnapshot: ...

    def frontend_action(
        self,
        operation: FrontendActionOperation,
    ) -> PackageSnapshot: ...


def invoke_process_url(
    registry: PackageRegistry,
    contexts: DirectContextFactory,
    binding: ProcessUrlBinding,
) -> ProcessUrlResult:
    identity = binding.identity
    route_context = contexts.route(identity)
    _, canonical, handler = registry.route_for_url(
        package_id=binding.package_id,
        ctx=route_context,
        url=binding.request.url,
    )
    if canonical != binding.request.url:
        raise PackageContractError("process URL changed during route resolution")
    method = getattr(handler, "process_url", None)
    if not callable(method):
        raise PackageContractError(
            "routed handler must define process_url(ctx, request)"
        )
    result = method(contexts.process(identity), binding.request)
    if type(result) is not ProcessUrlResult:
        raise PackageReturnContractError(
            "handler.process_url must return ProcessUrlResult"
        )
    return result


def invoke_render(
    registry: PackageRegistry,
    contexts: DirectContextFactory,
    operation: RenderOperation,
    binding: RenderBinding,
) -> RenderResult:
    identity = binding.identity
    _, canonical, handler = registry.route_for_url(
        package_id=binding.package_id,
        ctx=contexts.route(identity),
        url=operation.url,
    )
    if canonical != operation.url:
        raise PackageContractError("render URL changed during route resolution")
    method = getattr(handler, "render", None)
    if not callable(method):
        raise PackageContractError(
            "routed handler must define render(ctx, url, capture)"
        )
    result = method(
        contexts.render(identity),
        operation.url,
        operation.capture,
    )
    if type(result) is not RenderResult:
        raise PackageReturnContractError("handler.render must return RenderResult")
    return result


def invoke_validation(
    registry: PackageRegistry,
    contexts: DirectContextFactory,
    resolver: ExactSnapshotResolver,
    operation: ValidationOperation,
) -> None:
    snapshot = resolver.validation(operation)
    if type(snapshot) is not PackageSnapshot or snapshot.kind != "candidate":
        raise PackageContractError(
            "candidate resolver returned the wrong snapshot kind"
        )
    if snapshot.candidate_id != operation.candidate_id:
        raise PackageContractError("candidate resolver returned the wrong candidate")
    if snapshot.digest != operation.tree_digest:
        raise PackageContractError("candidate resolver returned the wrong digest")
    loaded = registry.pin_exact(snapshot)
    context = contexts.lifecycle_prepare(_package_identity(snapshot.package_id))
    _invoke_none(loaded.lifecycle.prepare, context, "lifecycle.prepare")
    validate_frontend = getattr(resolver, "validate_candidate_frontend", None)
    if callable(validate_frontend):
        _invoke_none(validate_frontend, snapshot, "candidate frontend validation")
    trial_context = contexts.lifecycle_trial(_package_identity(snapshot.package_id))
    _invoke_none(loaded.lifecycle.trial, trial_context, "lifecycle.trial")


def invoke_activation_prepare(
    registry: PackageRegistry,
    contexts: DirectContextFactory,
    resolver: ExactSnapshotResolver,
    operation: ActivationPrepareOperation,
) -> None:
    snapshot = resolver.activation_prepare(operation)
    _require_snapshot(snapshot, kind="activation", package_id=operation.package_id)
    if snapshot.commit_oid != operation.expected_commit:
        raise PackageContractError("activation resolver returned the wrong commit")
    if snapshot.digest != operation.reviewed_digest:
        raise PackageContractError("activation resolver returned the wrong digest")
    loaded = registry.pin_exact(snapshot)
    context = contexts.lifecycle_prepare(_package_identity(operation.package_id))
    _invoke_none(loaded.lifecycle.prepare, context, "lifecycle.prepare")


def invoke_periodic(
    registry: PackageRegistry,
    contexts: DirectContextFactory,
    operation: PeriodicOperation,
    binding: PeriodicBinding,
) -> None:
    selection = operation.selection
    loaded = registry.pin_live(selection.site_ai_package_id)
    module = loaded.periodic
    if module is None:
        raise PackageContractError("package has no periodic.py")
    tasks = getattr(module, "TASKS", None)
    if not isinstance(tasks, Mapping):
        raise PackageContractError("periodic.py must define a TASKS mapping")
    try:
        task = tasks[selection.task_name]
    except KeyError:
        task = None
    if not callable(task):
        raise PackageContractError(
            f"periodic.TASKS has no callable {selection.task_name!r}"
        )
    result = task(contexts.periodic(binding.identity))
    require_periodic_none(result)


def invoke_frontend_action(
    registry: PackageRegistry,
    contexts: DirectContextFactory,
    resolver: ExactSnapshotResolver,
    operation: FrontendActionOperation,
) -> FrontendActionResult:
    snapshot = resolver.frontend_action(operation)
    _require_snapshot(
        snapshot,
        kind="frontend_action",
        package_id=operation.package_id,
    )
    if snapshot.commit_oid != operation.source_commit_oid:
        raise PackageContractError("frontend resolver returned the wrong commit")
    if snapshot.digest != operation.source_digest:
        raise PackageContractError("frontend resolver returned the wrong digest")
    loaded = registry.pin_exact(snapshot)
    if loaded.frontend is None:
        raise PackageContractError("package has no frontend.py")
    handle = getattr(loaded.frontend, "handle", None)
    if not callable(handle):
        raise PackageContractError("frontend.py must define handle(ctx, request)")
    context = contexts.frontend_action(_package_identity(operation.package_id))
    result = handle(context, operation.request)
    if type(result) is not FrontendActionResult:
        raise PackageReturnContractError(
            "frontend.handle must return FrontendActionResult"
        )
    return result


def require_process_result(value: object) -> ProcessUrlResult:
    if type(value) is not ProcessUrlResult:
        raise PackageReturnContractError("process_url must return ProcessUrlResult")
    return value


def require_render_result(
    value: object,
    *,
    body_max_bytes: int,
) -> RenderResult:
    maximum = _positive_limit(body_max_bytes, "body_max_bytes")
    if type(value) is not RenderResult:
        raise PackageReturnContractError("render must return RenderResult")
    if len(value.body) > maximum:
        raise PackageReturnContractError(f"render body exceeds {maximum} bytes")
    return value


def require_frontend_action_result(
    value: object,
    *,
    json_max_bytes: int,
) -> FrontendActionResult:
    maximum = _positive_limit(json_max_bytes, "json_max_bytes")
    if type(value) is not FrontendActionResult:
        raise PackageReturnContractError(
            "frontend.handle must return FrontendActionResult"
        )
    try:
        encoded = json.dumps(
            value.payload,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise PackageReturnContractError(
            "frontend action payload is not strict JSON"
        ) from exc
    if len(encoded) > maximum:
        raise PackageReturnContractError(
            f"frontend action payload exceeds {maximum} encoded bytes"
        )
    # Freeze exotic Mapping/list subclasses into the same builtin JSON value
    # that will cross the worker frame, before the transaction can commit.
    normalized = json.loads(encoded)
    return FrontendActionResult(normalized, status_code=value.status_code)


def require_lifecycle_none(value: object, *, entrypoint: str) -> None:
    if value is not None:
        raise PackageReturnContractError(f"{entrypoint} must return None")


def require_periodic_none(value: object) -> None:
    if value is not None:
        raise PackageReturnContractError("periodic task must return None")


def _package_identity(package_id: int):
    from aichiver.site_ai.runtime.context.base import RouteIdentity

    return RouteIdentity(
        package_id=package_id,
        apex_domain_id=None,
        apex_hostname=None,
    )


def _require_snapshot(
    value: object,
    *,
    kind: str,
    package_id: int,
) -> PackageSnapshot:
    if type(value) is not PackageSnapshot:
        raise TypeError("exact snapshot resolver must return PackageSnapshot")
    if value.kind != kind or value.package_id != package_id:
        raise PackageContractError(
            "exact snapshot resolver returned the wrong identity"
        )
    return value


def _invoke_none(function: object, argument: object, label: str) -> None:
    if not callable(function):
        raise PackageContractError(f"{label} is not callable")
    result = function(argument)
    require_lifecycle_none(result, entrypoint=label)


def _positive_limit(value: object, label: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if value <= 0:
        raise ValueError(f"{label} must be positive")
    return value


__all__ = [
    "ExactSnapshotResolver",
    "PackageReturnContractError",
    "invoke_activation_prepare",
    "invoke_frontend_action",
    "invoke_periodic",
    "invoke_process_url",
    "invoke_render",
    "invoke_validation",
    "require_frontend_action_result",
    "require_lifecycle_none",
    "require_periodic_none",
    "require_process_result",
    "require_render_result",
]
