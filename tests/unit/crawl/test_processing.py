from datetime import UTC, datetime

import pytest

from aichiver.crawl.processing import has_processing_facts, processing_outcome
from aichiver.db.enums import GetUrlErrorKind
from aichiver.packages.contracts import (
    CallObservations,
    FetchFailureObservation,
    PackageCallCancelled,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageSettlementFailed,
    PackageUnavailable,
)
from aichiver.packages.failures import bounded_call_error
from site_package_sdk import ProcessUrlResult


def test_bounded_call_error_preserves_exact_exception_prefix_and_500_characters():
    assert bounded_call_error(ValueError("short")) == "ValueError: short"
    message = "line one\n" + "界" * 600
    result = bounded_call_error(RuntimeError(message))
    assert result == ("RuntimeError: " + message)[:500]
    assert len(result) == 500


@pytest.mark.parametrize("result,expected", [
    (ProcessUrlResult.completed(), ("completed", None)),
    (ProcessUrlResult.skipped("not_needed"), ("skipped", None)),
    (ProcessUrlResult.deferred("later", retry_after_seconds=7), ("deferred", None)),
    (ProcessUrlResult.failed("network_error"), ("failed", GetUrlErrorKind.NETWORK_ERROR)),
])
def test_confirmed_result_mapping(result, expected):
    assert processing_outcome(result, CallObservations()) == expected


@pytest.mark.parametrize("failure,started,expected", [
    (PackageSettlementFailed("unknown receipt outcome"), True, (None, None)),
    (PackageCallCancelled("stop"), True, ("cancelled", None)),
    (PackageUnavailable("updating"), False, ("cancelled", None)),
    (PackageCallTimedOut("deadline"), False, ("cancelled", None)),
    (PackageCallTimedOut("deadline"), True, ("failed", GetUrlErrorKind.TIMEOUT)),
    (PackageCallFailed("ReadTimeout", "read timed out"), True, ("failed", GetUrlErrorKind.TIMEOUT)),
    (ValueError("invalid result"), True, ("failed", GetUrlErrorKind.VALIDATION_ERROR)),
])
def test_exception_mapping_preserves_unsettled_and_prestart_interruptions(failure, started, expected):
    assert processing_outcome(failure, CallObservations(started=started)) == expected


@pytest.mark.parametrize("status", ["completed", "skipped", "failed", "deferred", "cancelled"])
@pytest.mark.parametrize("has_fetch_failure", [False, True])
def test_only_processing_outcomes_or_confirmed_fetch_failure_have_facts(status, has_fetch_failure):
    observations = CallObservations(fetch_failure=(
        FetchFailureObservation(7, datetime(2026, 1, 1, tzinfo=UTC), GetUrlErrorKind.NETWORK_ERROR)
        if has_fetch_failure else None
    ))
    assert has_processing_facts(status, observations) is (
        status in {"completed", "skipped", "failed"} or has_fetch_failure
    )
