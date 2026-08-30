"""Process-URL binding, terminal CAS, and failure settlement."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse, ProcessUrlRequest, ProcessUrlResult

from aichiver.db.enums import ApexDomainStatus, GetUrlErrorKind
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.site_ai.extensions.frontier import (
    FailureCountAction,
    ProcessingSettlement,
    ProcessingSettlementKind,
    build_failure_processing_settlement,
    build_terminal_processing_settlement,
)
from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.protocol.failure_kinds import normalize_error_kind
from aichiver.site_ai.runtime.protocol.operations import ProcessUrlOperation
from aichiver.site_ai.runtime.recovery import hold_process_url_sweep_fence
from aichiver.site_ai.runtime.settlement.errors import (
    OperationSelectionConflict,
    OperationSettlementError,
)
from aichiver.site_ai.runtime.settlement.models import (
    FetchObservationBaseline,
    ProcessUrlBinding,
    StandardFetchFailureObservation,
)
from aichiver.site_ai.runtime.settlement.transactions import (
    independent_session,
    read_database_project_second,
    require_one_row,
    require_session,
)
from aichiver.time import encode_project_second, validate_project_second
from aichiver.url_identity import canonical_wire_url, reconstruct_persisted_url


def validate_fetch_observation(
    binding: ProcessUrlBinding | None,
    response: FetchedResponse,
) -> FetchedResponse:
    """Validate the default hook's staged current-URL GET observation."""

    if type(response) is not FetchedResponse:
        raise TypeError("fetch observation must be FetchedResponse")
    if binding is None:
        raise OperationSettlementError(
            "fetch observation is only available after process URL binding"
        )
    if response.request_method != "GET":
        raise OperationSettlementError(
            "standard process fetch observation must be a GET"
        )
    if canonical_wire_url(response.requested_url) != binding.request.url:
        raise OperationSettlementError(
            "standard process fetch observation belongs to another URL"
        )
    return response


def validate_fetch_failure_observation(
    binding: ProcessUrlBinding | None,
    requested_url: str,
    failure: BaseException,
) -> StandardFetchFailureObservation:
    """Validate one default-hook failure for the selected canonical GET."""

    if binding is None:
        raise OperationSettlementError(
            "fetch failure is only available after process URL binding"
        )
    if not isinstance(requested_url, str) or not requested_url:
        raise ValueError("fetch failure requested_url must be non-empty text")
    if not isinstance(failure, BaseException):
        raise TypeError("fetch failure must be an exception")
    if canonical_wire_url(requested_url) != binding.request.url:
        raise OperationSettlementError(
            "standard process fetch failure belongs to another URL"
        )
    return StandardFetchFailureObservation(GetUrlErrorKind(_failure_kind(failure)))


def load_process_url(
    session: Session,
    operation: ProcessUrlOperation,
) -> ProcessUrlBinding:
    if type(operation) is not ProcessUrlOperation:
        raise TypeError("operation must be ProcessUrlOperation")
    hold_process_url_sweep_fence(session, operation)
    selection = operation.selection
    row = session.execute(
        select(
            GetUrl.is_https,
            GetUrl.path,
            GetUrlState.last_processing_attempted_at,
            GetUrlState.last_fetch_attempted_at,
            GetUrlState.last_fetch_success_at,
            GetUrlState.last_http_status,
            GetUrlState.last_fetch_error_kind,
            GetUrlState.suppression_reason,
            FullDomain.subdomain,
            ApexDomain.id,
            ApexDomain.apex_hostname,
            ApexDomain.site_ai_package_id,
            ApexDomain.status,
            ApexDomain.site_ai_package_waiting,
            SiteAiPackage.is_active,
        )
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
        .where(GetUrl.id == selection.url_id)
    ).one_or_none()
    if row is None:
        raise OperationSelectionConflict("selected process URL no longer exists")
    attempted_at = _project_second_or_none(row.last_processing_attempted_at)
    if (
        attempted_at != selection.last_processing_attempted_at
        or row.suppression_reason != selection.suppression_reason
    ):
        raise OperationSelectionConflict(
            "selected process URL baseline changed before execution"
        )
    if (
        row.suppression_reason is not None
        or row.status != ApexDomainStatus.ACTIVE
        or row.site_ai_package_waiting is not False
        or row.is_active is not True
    ):
        raise OperationSelectionConflict(
            "selected process URL is no longer hard eligible"
        )
    url = reconstruct_persisted_url(
        apex_hostname=str(row.apex_hostname),
        subdomain=row.subdomain,
        is_https=bool(row.is_https),
        path=str(row.path),
    )
    return ProcessUrlBinding(
        package_id=int(row.site_ai_package_id),
        request=ProcessUrlRequest(
            url=url,
            url_id=selection.url_id,
            apex_domain_id=int(row.id),
            apex_hostname=str(row.apex_hostname),
        ),
        fetch_baseline=FetchObservationBaseline(
            last_fetch_attempted_at=_project_second_or_none(
                row.last_fetch_attempted_at
            ),
            last_fetch_success_at=_project_second_or_none(row.last_fetch_success_at),
            last_http_status=row.last_http_status,
            last_fetch_error_kind=row.last_fetch_error_kind,
        ),
    )


def settle_process_url(
    session: Session,
    urls: DirectUrls,
    operation: ProcessUrlOperation,
    result: ProcessUrlResult,
    fetch_observation: FetchedResponse | None,
    fetch_failure: StandardFetchFailureObservation | None,
    fetch_baseline: FetchObservationBaseline,
) -> None:
    if type(operation) is not ProcessUrlOperation:
        raise TypeError("operation must be ProcessUrlOperation")
    if type(result) is not ProcessUrlResult:
        raise TypeError("result must be ProcessUrlResult")
    if result.outcome not in {"completed", "skipped"}:
        raise ValueError("only terminal process results can be settled")
    outcome = (
        ProcessingSettlementKind.COMPLETED
        if result.outcome == "completed"
        else ProcessingSettlementKind.SKIPPED
    )
    settled_at = read_database_project_second(session)
    settlement = build_terminal_processing_settlement(
        operation.selection,
        outcome=outcome,
        database_now=settled_at,
        suppression=urls.suppression_change,
    )
    apply_processing_settlement(session, settlement)
    if fetch_observation is not None and fetch_failure is not None:
        raise ValueError("process settlement has conflicting fetch observations")
    if fetch_observation is not None:
        apply_standard_fetch_observation(
            session,
            url_id=operation.selection.url_id,
            observed_at=settlement.settlement_second,
            response=fetch_observation,
            baseline=fetch_baseline,
        )
    elif fetch_failure is not None:
        apply_standard_fetch_failure(
            session,
            url_id=operation.selection.url_id,
            observed_at=settlement.settlement_second,
            failure=fetch_failure,
            baseline=fetch_baseline,
        )


def record_process_url_failure(
    session_factory: Callable[[], Session],
    operation: ProcessUrlOperation,
    failure: BaseException,
    *,
    fetch_failure: StandardFetchFailureObservation | None,
    fetch_baseline: FetchObservationBaseline | None,
) -> None:
    if type(operation) is not ProcessUrlOperation:
        raise TypeError("operation must be ProcessUrlOperation")
    with independent_session(session_factory) as session:
        hold_process_url_sweep_fence(session, operation)
        settlement = build_failure_processing_settlement(
            operation.selection,
            database_now=read_database_project_second(session),
            error_kind=_failure_kind(failure),
        )
        apply_processing_settlement(session, settlement)
        if fetch_failure is not None:
            if fetch_baseline is None:
                raise OperationSettlementError(
                    "staged fetch failure has no selection baseline"
                )
            apply_standard_fetch_failure(
                session,
                url_id=operation.selection.url_id,
                observed_at=settlement.settlement_second,
                failure=fetch_failure,
                baseline=fetch_baseline,
            )
        session.commit()


def record_deferred_fetch_failure(
    session_factory: Callable[[], Session],
    operation: ProcessUrlOperation,
    *,
    fetch_failure: StandardFetchFailureObservation | None,
    fetch_baseline: FetchObservationBaseline,
) -> None:
    """Persist a caught standard-fetch failure without a processing outcome."""

    if type(operation) is not ProcessUrlOperation:
        raise TypeError("operation must be ProcessUrlOperation")
    if fetch_failure is None:
        return
    with independent_session(session_factory) as session:
        hold_process_url_sweep_fence(session, operation)
        apply_standard_fetch_failure(
            session,
            url_id=operation.selection.url_id,
            observed_at=read_database_project_second(session),
            failure=fetch_failure,
            baseline=fetch_baseline,
        )
        session.commit()


def apply_processing_settlement(
    session: Session,
    settlement: ProcessingSettlement,
) -> None:
    """Apply one URL terminal baseline CAS without committing the session."""

    require_session(session)
    if type(settlement) is not ProcessingSettlement:
        raise TypeError("settlement must be ProcessingSettlement")
    session.flush()
    values: dict[str, object] = {
        "url_id": settlement.url_id,
        "expected_attempted_at": settlement.expected_last_processing_attempted_at,
        "expected_suppression_reason": settlement.expected_suppression_reason,
        "settlement_second": settlement.settlement_second,
        "new_suppression_reason": settlement.new_suppression_reason,
    }
    assignments = [
        "last_processing_attempted_at = :settlement_second",
        "suppression_reason = :new_suppression_reason",
    ]
    if settlement.write_success:
        if settlement.success_at != settlement.settlement_second:
            raise ValueError("processing success must reuse the settlement second")
        assignments.append("last_processing_success_at = :settlement_second")
    elif settlement.success_at is not None:
        raise ValueError("non-success processing settlement has no success time")

    if settlement.kind in {
        ProcessingSettlementKind.COMPLETED,
        ProcessingSettlementKind.SKIPPED,
    }:
        if settlement.error_kind is not None:
            raise ValueError("successful processing settlement must clear error_kind")
        if settlement.failure_count_action is not FailureCountAction.RESET:
            raise ValueError("successful processing settlement must reset failures")
        assignments.extend(
            (
                "last_processing_error_kind = NULL",
                "processing_consecutive_failures = 0",
            )
        )
        if settlement.kind is ProcessingSettlementKind.COMPLETED:
            values["processing_completed_max"] = SIGNED_INT32_MAX
            assignments.append(
                "processing_completed_count = CASE"
                " WHEN processing_completed_count < :processing_completed_max"
                " THEN processing_completed_count + 1"
                " ELSE processing_completed_count END"
            )
    elif settlement.kind is ProcessingSettlementKind.FAILURE:
        if settlement.failure_count_action is not FailureCountAction.INCREMENT:
            raise ValueError("failure processing settlement must increment failures")
        try:
            error_code = GetUrlErrorKind(settlement.error_kind).code
        except (TypeError, ValueError) as exc:
            raise ValueError("processing failure has an unknown error kind") from exc
        values["error_kind"] = error_code
        assignments.extend(
            (
                "last_processing_error_kind = :error_kind",
                "processing_consecutive_failures = "
                "LEAST(processing_consecutive_failures + 1, 32767)",
            )
        )
    else:
        raise ValueError("unsupported processing settlement kind")

    statement = text(
        "UPDATE get_url_states SET "
        + ", ".join(assignments)
        + " WHERE url_id = :url_id"
        " AND last_processing_attempted_at IS NOT DISTINCT FROM :expected_attempted_at"
        " AND suppression_reason IS NOT DISTINCT FROM :expected_suppression_reason"
    )
    result = session.execute(statement, values)
    require_one_row(result, "processing")


def apply_standard_fetch_observation(
    session: Session,
    *,
    url_id: int,
    observed_at: int,
    response: FetchedResponse,
    baseline: FetchObservationBaseline,
) -> None:
    """Persist one staged default-hook GET observation without committing."""

    require_session(session)
    if isinstance(url_id, bool) or not isinstance(url_id, int):
        raise TypeError("url_id must be an integer")
    timestamp = validate_project_second(observed_at)
    if type(response) is not FetchedResponse:
        raise TypeError("response must be FetchedResponse")
    if response.request_method != "GET":
        raise ValueError("standard fetch observation must be a GET")
    values = _fetch_baseline_values(baseline)
    values.update(
        {
            "url_id": url_id,
            "observed_at": timestamp,
            "http_status": response.status_code,
        }
    )
    result = session.execute(
        text(
            "UPDATE get_url_states SET"
            " last_fetch_attempted_at = :observed_at,"
            " last_fetch_success_at = :observed_at,"
            " last_http_status = :http_status,"
            " last_fetch_error_kind = NULL"
            " WHERE url_id = :url_id" + _FETCH_BASELINE_CAS
        ),
        values,
    )
    require_one_row(result, "standard fetch observation")


def apply_standard_fetch_failure(
    session: Session,
    *,
    url_id: int,
    observed_at: int,
    failure: StandardFetchFailureObservation,
    baseline: FetchObservationBaseline,
) -> None:
    """Persist one failed default-hook GET while preserving last success time."""

    require_session(session)
    if isinstance(url_id, bool) or not isinstance(url_id, int):
        raise TypeError("url_id must be an integer")
    timestamp = validate_project_second(observed_at)
    if not isinstance(failure, StandardFetchFailureObservation):
        raise TypeError("failure must be StandardFetchFailureObservation")
    values = _fetch_baseline_values(baseline)
    values.update(
        {
            "url_id": url_id,
            "observed_at": timestamp,
            "fetch_error_kind": failure.error_kind.code,
        }
    )
    result = session.execute(
        text(
            "UPDATE get_url_states SET"
            " last_fetch_attempted_at = :observed_at,"
            " last_http_status = NULL,"
            " last_fetch_error_kind = :fetch_error_kind"
            " WHERE url_id = :url_id" + _FETCH_BASELINE_CAS
        ),
        values,
    )
    require_one_row(result, "standard fetch failure")


_FETCH_BASELINE_CAS = (
    " AND last_fetch_attempted_at IS NOT DISTINCT FROM :expected_fetch_attempted_at"
    " AND last_fetch_success_at IS NOT DISTINCT FROM :expected_fetch_success_at"
    " AND last_http_status IS NOT DISTINCT FROM :expected_http_status"
    " AND last_fetch_error_kind IS NOT DISTINCT FROM :expected_fetch_error_kind"
)


def _fetch_baseline_values(
    baseline: FetchObservationBaseline,
) -> dict[str, object]:
    if not isinstance(baseline, FetchObservationBaseline):
        raise TypeError("baseline must be FetchObservationBaseline")
    return {
        "expected_fetch_attempted_at": baseline.last_fetch_attempted_at,
        "expected_fetch_success_at": baseline.last_fetch_success_at,
        "expected_http_status": baseline.last_http_status,
        "expected_fetch_error_kind": (
            None
            if baseline.last_fetch_error_kind is None
            else baseline.last_fetch_error_kind.code
        ),
    }


def require_process_binding(
    value: object,
    operation: ProcessUrlOperation,
) -> ProcessUrlBinding:
    if type(value) is not ProcessUrlBinding:
        raise TypeError("load_process_url must return ProcessUrlBinding")
    if value.request.url_id != operation.selection.url_id:
        raise OperationSelectionConflict(
            "reloaded process URL does not match the selected URL ID"
        )
    return value


def _project_second_or_none(value: object) -> int | None:
    if value is None:
        return None
    return encode_project_second(value)  # type: ignore[arg-type]


def _failure_kind(failure: BaseException) -> str:
    explicit = getattr(failure, "failure_kind", None) or getattr(
        failure,
        "error_kind",
        None,
    )
    return normalize_error_kind(explicit or type(failure).__name__)


__all__ = [
    "apply_processing_settlement",
    "apply_standard_fetch_failure",
    "apply_standard_fetch_observation",
    "load_process_url",
    "record_deferred_fetch_failure",
    "record_process_url_failure",
    "require_process_binding",
    "settle_process_url",
    "validate_fetch_failure_observation",
    "validate_fetch_observation",
]
