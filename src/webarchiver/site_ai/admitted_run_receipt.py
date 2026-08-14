"""Shared fail-closed binding for reviewable real-generation run reports."""

from __future__ import annotations

from collections.abc import Mapping
import re

PREFLIGHT_RECEIPT_PROFILE = "webarchiver-site-ai-preflight-receipt-binding-v1"
_ROUND_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_RECEIPT_KEYS = frozenset(
    {
        "profile",
        "status",
        "binding",
        "preflight_round",
        "report_sha256",
        "harness_sha256",
    }
)


def admitted_run_receipt_is_verified(document: Mapping[str, object]) -> bool:
    """Return whether one finalized run carries its exact verified preflight bind."""

    run_round = document.get("round")
    harness_sha256 = document.get("harness_sha256")
    sections = document.get("sections")
    receipt = sections.get("preflight_receipt") if type(sections) is dict else None
    if (
        document.get("mode") != "run"
        or type(run_round) is not str
        or _ROUND_RE.fullmatch(run_round) is None
        or type(harness_sha256) is not str
        or _SHA256_RE.fullmatch(harness_sha256) is None
        or type(receipt) is not dict
        or set(receipt) != _RECEIPT_KEYS
    ):
        return False
    preflight_round = receipt.get("preflight_round")
    report_sha256 = receipt.get("report_sha256")
    receipt_harness = receipt.get("harness_sha256")
    return bool(
        type(receipt.get("profile")) is str
        and receipt.get("profile") == PREFLIGHT_RECEIPT_PROFILE
        and type(receipt.get("status")) is str
        and receipt.get("status") == "ready"
        and type(receipt.get("binding")) is str
        and receipt.get("binding") == "verified"
        and type(preflight_round) is str
        and _ROUND_RE.fullmatch(preflight_round) is not None
        and preflight_round != run_round
        and type(report_sha256) is str
        and _SHA256_RE.fullmatch(report_sha256) is not None
        and type(receipt_harness) is str
        and receipt_harness == harness_sha256
    )


def require_verified_admitted_run_receipt(
    document: Mapping[str, object],
) -> None:
    if not admitted_run_receipt_is_verified(document):
        raise ValueError("admitted run preflight receipt is unavailable")


__all__ = [
    "PREFLIGHT_RECEIPT_PROFILE",
    "admitted_run_receipt_is_verified",
    "require_verified_admitted_run_receipt",
]
