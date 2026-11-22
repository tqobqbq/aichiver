"""Record unknown failures, batching Package 0 independently of site tasks."""

from __future__ import annotations

from collections.abc import Callable
import traceback

from sqlalchemy import select

from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import ApexDomain, RuntimeFailureEvent
from aichiver.packages.contracts import Invocation, PackageCallFailed
from aichiver.packages.failures import RuntimeFailureCategory, classify_runtime_failure
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.url_identity import extract_apex_domain


def runtime_failure_handler(session_factory: Callable):
    def report(snapshot: RuntimeSnapshot, invocation: Invocation, error: Exception) -> None:
        category = classify_runtime_failure(error)
        if category not in {RuntimeFailureCategory.UNKNOWN, RuntimeFailureCategory.CRASH}:
            return
        request = invocation.kwargs.get("request")
        apex_id = getattr(request, "apex_domain_id", None)
        if apex_id is None:
            apex_id = invocation.kwargs.get("apex_id")
        context = {
            "category": category.value,
            "exit_diagnostic": getattr(error, "exit_diagnostic", None),
            "entry": invocation.entry, "function": invocation.function_name,
            "url": invocation.url, "url_id": getattr(request, "url_id", None),
            "type": error.error_kind if isinstance(error, PackageCallFailed) else type(error).__name__,
            "message": error.remote_message if isinstance(error, PackageCallFailed) else str(error),
            "traceback": (error.remote_traceback if isinstance(error, PackageCallFailed)
                          else "".join(traceback.format_exception(error))),
        }
        with session_factory() as db:
            if apex_id is None and invocation.url is not None:
                apex_id = db.scalar(select(ApexDomain.id).where(
                    ApexDomain.apex_hostname == extract_apex_domain(invocation.url),
                ))
            if snapshot.package_id == 0:
                db.add(RuntimeFailureEvent(
                    revision=snapshot.revision, apex_domain_id=apex_id,
                    context=context,
                ))
            else:
                AuthoringJobRepository(db).runtime_failure(
                    snapshot.package_id, snapshot.revision, apex_domain_id=apex_id, context=context,
                )
            db.commit()

    return report
