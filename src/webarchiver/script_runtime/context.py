from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from sqlalchemy.orm import Session

from webarchiver.candidate_discovery.types import DiscoveredUrlStage, FastFeedbackClass
from webarchiver.db.enums import DdlMode
from webarchiver.db.models import Artifact, CrawlerScript
from webarchiver.db.session import current_trial_schema
from webarchiver.script_runtime.custom_tables import (
    CustomTableUnitOfWork,
    delete_custom_rows,
    ensure_custom_table,
    select_custom_rows,
    update_custom_rows,
    write_custom_rows,
)
from webarchiver.script_runtime.contracts import UrlAdmission
from webarchiver.script_runtime.helpers import (
    can_enable_real_ddl,
    get_script_trial_summary,
    get_or_create_content_type_code,
    get_or_create_scheme_code,
    record_script_trial,
)
from webarchiver.script_runtime.plan_progress import report_plan_progress
from webarchiver.storage.shared import (
    find_get_url_by_identity,
    get_or_create_apex_domain,
    get_or_create_full_domain,
    get_or_create_post_url,
    get_or_create_request_body,
    get_or_create_url,
    ingest_discovered_url,
    persisted_url_identity,
    store_artifact,
)


@dataclass(frozen=True, slots=True)
class ScriptContext:
    db: Session
    script_id: int

    def plan_progress(self, kind: str = "explicit") -> None:
        """Emit a cooperative progress edge for an isolated active plan.

        The call is a no-op outside a process-supervised plan, so existing
        scripts can use it without coupling themselves to the scheduler.
        """

        report_plan_progress(kind)

    def get_script(self) -> CrawlerScript | None:
        return self.db.query(CrawlerScript).filter(CrawlerScript.id == self.script_id).one_or_none()

    def can_enable_real_ddl(self) -> bool:
        return can_enable_real_ddl(self.db, self.script_id)

    def in_trial_sandbox(self) -> bool:
        return current_trial_schema() is not None

    def ensure_custom_table(self, name: str, columns: Mapping[str, str] | Sequence[tuple[str, str]]) -> dict[str, object]:
        db, script_id, _ = self._custom_table_scope()
        result = ensure_custom_table(db, script_id=script_id, name=name, columns=columns)
        if result.get("status") == "applied":
            report_plan_progress("table_ensure")
        return result

    def write_custom_rows(self, name: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, object]:
        db, script_id, uow = self._custom_table_scope()
        result = write_custom_rows(
            db,
            script_id=script_id,
            name=name,
            rows=rows,
            uow=uow,
        )
        if int(result.get("written") or 0) > 0:
            report_plan_progress("table_insert")
        return result

    def select_custom_rows(
        self,
        name: str,
        *,
        where: Mapping[str, Any] | None = None,
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        db, script_id, _ = self._custom_table_scope()
        return select_custom_rows(
            db,
            script_id=script_id,
            name=name,
            where=where,
            order_by=order_by,
            descending=descending,
            limit=limit,
        )

    def update_custom_rows(
        self, name: str, *, values: Mapping[str, Any], where: Mapping[str, Any]
    ) -> dict[str, object]:
        db, script_id, uow = self._custom_table_scope()
        result = update_custom_rows(
            db,
            script_id=script_id,
            name=name,
            values=values,
            where=where,
            uow=uow,
        )
        if int(result.get("updated") or 0) > 0:
            report_plan_progress("table_update")
        return result

    def delete_custom_rows(self, name: str, *, where: Mapping[str, Any]) -> dict[str, object]:
        db, script_id, uow = self._custom_table_scope()
        result = delete_custom_rows(
            db,
            script_id=script_id,
            name=name,
            where=where,
            uow=uow,
        )
        if int(result.get("deleted") or 0) > 0:
            report_plan_progress("table_delete")
        return result

    def _custom_table_scope(
        self,
    ) -> tuple[Session, int, CustomTableUnitOfWork]:
        """Resolve custom-table authority from the platform runtime binding."""

        from webarchiver.script_runtime.binding import _current_runtime_binding

        binding = _current_runtime_binding()
        if self.db is not binding.db:
            raise RuntimeError(
                "ScriptContext database does not match the bound script runtime"
            )
        if self.script_id != binding.script_id:
            raise RuntimeError(
                "ScriptContext script identity does not match the bound script runtime"
            )
        return binding.db, binding.script_id, binding.custom_table_uow

    def trial_summary(self) -> dict[str, object]:
        return get_script_trial_summary(self.db, self.script_id)

    def record_trial(
        self,
        *,
        capture_kind: str,
        capture_id: int | None,
        success: bool,
        self_validation_passed: bool,
        validation_report_json: dict | None,
        ddl_mode: DdlMode = DdlMode.SIMULATE,
        commit: bool = True,
    ):
        # Active plan runtimes own the outer transaction. A plan may still use
        # this convenience method directly, but it must not commit halfway
        # through a slice.
        try:
            from webarchiver.script_runtime.binding import current_runtime

            if current_runtime().defer_commit:
                commit = False
        except RuntimeError:
            pass
        return record_script_trial(
            self.db,
            script_id=self.script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
            ddl_mode=ddl_mode,
            commit=commit,
        )

    def scheme_code(self, value: str) -> int:
        return get_or_create_scheme_code(self.db, value)

    def content_type_code(self, value: str) -> int:
        return get_or_create_content_type_code(self.db, value)

    def get_or_create_apex_domain(self, url: str):
        return get_or_create_apex_domain(self.db, url)

    def get_or_create_full_domain(self, url: str):
        return get_or_create_full_domain(self.db, url)

    def get_or_create_request_body(self, data: bytes, content_type: str):
        result = get_or_create_request_body(self.db, data, content_type)
        if not isinstance(self.db, Session):
            return result
        artifact = self.db.get(Artifact, result.artifact_id)
        if artifact is None:
            raise RuntimeError("request body Artifact disappeared after storage")
        try:
            from webarchiver.script_runtime.binding import current_runtime

            runtime = current_runtime()
        except RuntimeError:
            pass
        else:
            runtime.record_stored_artifact(artifact)
        return result

    def get_or_create_url(self, url: str):
        return get_or_create_url(self.db, url)

    def get_or_create_post_url(self, url: str, *, request_content_type: str):
        return get_or_create_post_url(self.db, url, request_content_type=request_content_type)

    def ingest_discovered_url(
        self,
        url: str,
        *,
        score: int,
        topic_score: int,
        uncertainty: int,
    ) -> DiscoveredUrlStage:
        try:
            from webarchiver.script_runtime.binding import current_runtime

            current_runtime()
        except RuntimeError:
            previous = find_get_url_by_identity(self.db, url, include_deleted=True)
            row = ingest_discovered_url(self.db, url)
            row.score = score
            row.topic_score = topic_score
            row.uncertainty = uncertainty
            admission = UrlAdmission(
                url_id=int(row.id),
                existed_before=previous is not None,
                last_success_at_before=previous.last_success_at if previous is not None else None,
            )
            return DiscoveredUrlStage(
                accepted=True,
                canonical_url=str(row.original_url),
                url_id=admission.url_id,
                fast_feedback_class=_fast_feedback_class(admission),
            )

        from webarchiver.script_runtime.gateway import RoutedUrlGateway

        result = RoutedUrlGateway(current_runtime()).stage_discovery(
            url,
            score=score,
            topic_score=topic_score,
            uncertainty=uncertainty,
        )
        return DiscoveredUrlStage(
            accepted=result.accepted,
            canonical_url=result.decision.canonical_url,
            url_id=result.url_id,
        )

    def should_flush_discovered_urls(self) -> bool:
        try:
            from webarchiver.script_runtime.binding import current_runtime

            runtime = current_runtime()
        except RuntimeError:
            return False
        return runtime.url_pool.should_flush()

    def flush_discovered_urls(self, candidates) -> None:
        try:
            from webarchiver.script_runtime.binding import current_runtime

            runtime = current_runtime()
        except RuntimeError:
            return
        admissions = runtime.url_pool.flush_with_history(runtime.db)
        for candidate in candidates:
            admission = admissions.get(persisted_url_identity(candidate.url))
            if admission is None:
                raise RuntimeError("staged discovered URL is missing from the batch flush")
            candidate.url_id = admission.url_id
            candidate.fast_feedback_class = _fast_feedback_class(admission)

    def ingest_discovered_url_immediately(self, url: str):
        return ingest_discovered_url(self.db, url)

    def store_artifact(self, data: bytes, content_type: str | None):
        result = store_artifact(self.db, data, content_type)
        artifact_id = getattr(result, "id", None)
        if (
            isinstance(artifact_id, int)
            and not isinstance(artifact_id, bool)
            and artifact_id > 0
        ):
            try:
                from webarchiver.script_runtime.binding import current_runtime

                runtime = current_runtime()
            except RuntimeError:
                # ScriptContext remains usable by platform code outside a
                # bound authored-script execution; there is no live proof to
                # attribute in that case.
                pass
            else:
                runtime.record_stored_artifact(result)
        report_plan_progress("artifact_store")
        return result


def _fast_feedback_class(admission: UrlAdmission | None) -> FastFeedbackClass | None:
    if admission is None:
        return None
    if not admission.existed_before:
        return FastFeedbackClass.NEW
    if admission.last_success_at_before is None:
        return FastFeedbackClass.EXISTING_UNFETCHED
    return FastFeedbackClass.EXISTING_FETCHED
