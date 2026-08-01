from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, NoReturn

import xxhash
from sqlalchemy.orm import Session

from webarchiver.application.platform_failures import (
    is_non_durable_platform_failure,
    iter_exception_graph,
)
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.enums import CaptureStatus, ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    CrawlerScript,
    GetCapture,
    PostCapture,
    SiteAiPackage,
    SiteAiRecordView,
    SiteAiTrialRun,
)
from webarchiver.db.session import current_trial_schema, fail_closed_savepoint
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.script_runtime.binding import (
    ArtifactPersistenceIdentity,
    CaptureRecordWriteReceipt,
    CaptureRecordWriteRequest,
    RecordPersistenceIdentity,
    ScriptRecordPersistenceError,
    artifact_persistence_identity,
    record_persistence_identity,
    verify_artifact_persistence_identities,
    verify_record_persistence_identities,
)
from webarchiver.script_runtime.contracts import CaptureDeferred
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.script_runtime.result_envelope import project_capture_result
from webarchiver.site_ai import execution_assertions
from webarchiver.site_ai.artifact_refs import (
    ARTIFACT_ID_REF_KEYS,
    ARTIFACT_STORAGE_REF_KEYS,
    MAX_DISTINCT_ARTIFACT_REFS,
    SOURCE_CAPTURE_REF_KEY,
    ArtifactReferenceIdentity,
    ArtifactReferenceLimitError,
    ArtifactReferenceSummary,
    artifact_reference_identity,
    is_artifact_ref_mapping,
    is_nested_artifact_ref_value,
    source_capture_artifact_ref,
    summarize_artifact_refs,
)
from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.contracts import PRODUCTION_PACKAGE_STATUSES, RenderResult
from webarchiver.site_ai.errors import (
    SiteAiArtifactIntegrityError,
    SiteAiPlatformPersistenceError,
    SitePackageError,
)
from webarchiver.site_ai.package_crawlers import (
    manifest_crawler_for_script,
    registered_crawler_for_manifest,
)
from webarchiver.site_ai.package_governance import record_production_success
from webarchiver.site_ai.governance_locks import (
    PackageGovernanceIdentity,
    TrialGovernanceIdentity,
)
from webarchiver.site_ai.trial_governance import (
    candidate_package_for_apex,
    current_trial_run,
    freeze_package_for_failure,
    frozen_package_for_apex,
    latest_trial_run,
    package_for_script,
    record_trial_failure,
    record_trial_success,
    staging_package_for_apex,
)
from webarchiver.site_ai.package_runtime import (
    package_dir_from_script_path,
    render_url as render_site_package_url,
)
from webarchiver.site_ai.production_review import (
    ProductionReviewRunner,
    run_due_production_review,
)
from webarchiver.site_ai.records import (
    PRODUCTION_STAGE,
    STAGING_STAGE,
    RecordViewBatchLimitError,
    RecordViewBatchLimits,
    _locked_artifact_reference_rows,
    record_views_from_result,
    store_record_views,
)
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    assert_artifact_refs,
    assert_render_contains_record,
    assert_route_resolved,
)
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import store_artifact
from webarchiver.time import unix_seconds


ExecuteWithScript = Callable[..., ScriptExecutionResult]


@dataclass(slots=True)
class SiteAiRouteSelection:
    route_name: str
    script: CrawlerScript


@dataclass(frozen=True, slots=True)
class TrialArtifactSnapshot:
    artifact_id: int
    storage_path: str
    size_bytes: int
    content_hash: str
    storage: Any


@dataclass(frozen=True, slots=True)
class _ResolvedArtifactReferences:
    summary: ArtifactReferenceSummary
    rows: dict[ArtifactReferenceIdentity, Artifact]


@dataclass(frozen=True, slots=True)
class _TrustedCaptureProvenance:
    source_url: str
    crawl_time: int
    artifact_id: int
    capture_kind: str
    content_type: str


@dataclass(slots=True)
class _ProcessedSiteAiCapture:
    record_count: int
    requires_public_settlement: bool
    trial_schema: str | None
    trial_records: tuple[RecordPersistenceIdentity, ...] | None
    deferred_persist: bool
    trial_artifacts: tuple[TrialArtifactSnapshot, ...]


_MAX_TRIAL_ARTIFACT_COUNT = MAX_DISTINCT_ARTIFACT_REFS
_MAX_TRIAL_ARTIFACT_BYTES_PER_ITEM = 128 * 1024 * 1024
_MAX_TRIAL_ARTIFACT_TOTAL_BYTES = 512 * 1024 * 1024


class SiteAiExecutionService:
    def __init__(
        self,
        *,
        load_script_module_fn: Callable[[str], Any],
        execute_with_script: ExecuteWithScript,
        production_review_runner: ProductionReviewRunner | None = None,
        artifact_storage_factory: Callable[[], Any] = build_artifact_storage,
    ) -> None:
        self._load_script_module = load_script_module_fn
        self._execute_with_script = execute_with_script
        self._production_review_runner = production_review_runner
        self._artifact_storage_factory = artifact_storage_factory

    def execute_controlled_apex(
        self,
        db: Session,
        *,
        apex: ApexDomain,
        url: str,
        **capture_kwargs: object,
    ) -> ScriptExecutionResult | TrialBlockedResult | TrialCapturedResult | None:
        if not isinstance(db, Session):
            return None

        staging = staging_package_for_apex(db, apex.id)
        if staging is not None:
            return self.execute_package(
                db,
                url=url,
                package=staging,
                stage=STAGING_STAGE,
                **capture_kwargs,
            )

        candidate = candidate_package_for_apex(db, apex.id)
        if candidate is not None:
            trial = latest_trial_run(db, candidate)
            return TrialBlockedResult(
                package_id=candidate.id,
                trial_run_id=trial.id,
                url=url,
                reason="site_ai_candidate_pending_review",
            )

        frozen = frozen_package_for_apex(db, apex.id)
        if frozen is not None and getattr(apex, "status", None) == "paused":
            trial = latest_trial_run(db, frozen)
            return TrialBlockedResult(
                package_id=frozen.id,
                trial_run_id=trial.id,
                url=url,
                reason="site_ai_apex_frozen",
            )
        return None

    def try_execute_route_script(
        self,
        db: Session,
        *,
        apex: ApexDomain,
        url: str,
        **capture_kwargs: object,
    ) -> ScriptExecutionResult | None:
        if not isinstance(db, Session):
            return None
        route_script_id = route_script_id_for_apex(apex)
        script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
        package = (
            package_for_script(db, apex_domain_id=apex.id, script_id=script.id)
            if isinstance(db, Session)
            else None
        )
        if package is not None and package.status in PRODUCTION_PACKAGE_STATUSES:
            return self.execute_package(db, url=url, package=package, stage=PRODUCTION_STAGE, **capture_kwargs)
        return None

    def execute_package(
        self,
        db: Session,
        *,
        url: str,
        package: SiteAiPackage,
        stage: str,
        **capture_kwargs: object,
    ) -> ScriptExecutionResult | TrialCapturedResult:
        worker_boundary_rejected = bool(capture_kwargs.get("use_worker"))
        if worker_boundary_rejected:
            # This is a platform isolation limitation, not evidence that an
            # authored package failed. Reject before loading trial governance
            # and never mutate package state.
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                rollback()
            raise SiteAiPlatformPersistenceError(
                "site AI package execution cannot cross the worker process boundary "
                "until the worker atomically validates and stores record views"
            )
        package_id = int(package.id)
        trial: SiteAiTrialRun | None = None
        trial_run_id: int | None = None
        governance_identity: PackageGovernanceIdentity | TrialGovernanceIdentity | None = None
        success_commit_failed = False
        try:
            if stage == STAGING_STAGE:
                trial = current_trial_run(db, package)
                trial_run_id = int(trial.id)
                governance_identity = TrialGovernanceIdentity.capture(package, trial)
            elif stage == PRODUCTION_STAGE:
                governance_identity = PackageGovernanceIdentity.capture(package)
            if stage == STAGING_STAGE and trial is None:
                raise SiteAiPlatformPersistenceError(
                    "site AI staging execution has no trial run"
                )
            selection = self.route_package_script(db, package=package, url=url, stage=stage)
            script = selection.script
            contract = load_template_contract(Path(package.package_path), script_path=script.script_path)
            trial_context = (
                self.trial_context(db, package=package, trial=trial)
                if stage == STAGING_STAGE and trial is not None
                else nullcontext()
            )
            processed_capture: _ProcessedSiteAiCapture | None = None
            with trial_context as trial_db:
                execution_db = trial_db if trial_db is not None else db
                execution_kwargs = dict(capture_kwargs)

                def write_capture_record(
                    request: CaptureRecordWriteRequest,
                ) -> CaptureRecordWriteReceipt:
                    nonlocal processed_capture
                    if processed_capture is not None:
                        raise SiteAiPlatformPersistenceError(
                            "site AI record writer was invoked more than once"
                        )
                    payload = dict(request.evidence)
                    if request.record_view is not None:
                        payload["record_view"] = dict(request.record_view)
                    internal_result = ScriptExecutionResult(
                        script_path=script.script_path,
                        script_id=script.id,
                        capture_id=request.capture_id,
                        capture_kind=request.capture_kind,
                        result=payload,
                        is_trial=stage == STAGING_STAGE,
                        trial_run_id=trial.id if trial is not None else None,
                    )
                    records, persist_records, trial_artifacts = (
                        _validated_site_ai_records(
                            execution_db,
                            url=url,
                            package=package,
                            contract=contract,
                            result=internal_result,
                            stage=stage,
                            script_id=script.id,
                            script_path=script.script_path,
                            artifact_storage_factory=self._artifact_storage_factory,
                            stored_artifact_ids=request.stored_artifact_ids,
                        )
                    )
                    trial_schema = (
                        current_trial_schema() if stage == STAGING_STAGE else None
                    )
                    isolated_trial = trial_schema is not None
                    if not isolated_trial:
                        self._record_site_ai_success(
                            execution_db,
                            result=internal_result,
                            stage=stage,
                            trial=trial,
                            identity=governance_identity,
                        )
                        persisted_records = _persist_site_ai_records(
                            execution_db,
                            url=url,
                            package=package,
                            contract=contract,
                            records=records,
                            persist=persist_records,
                            stage=stage,
                            staging_run_id=package.staging_run_id or "",
                            script_id=script.id,
                        )
                        saved_record_count: int | None = len(persisted_records)
                        trial_records = None
                        deferred_persist = False
                        trial_artifacts = ()
                    else:
                        persisted_records = _persist_site_ai_records(
                            execution_db,
                            url=url,
                            package=package,
                            contract=contract,
                            records=records,
                            persist=persist_records,
                            stage=stage,
                            staging_run_id=package.staging_run_id or "",
                            script_id=script.id,
                        )
                        saved_record_count = None
                        trial_records = tuple(persisted_records)
                        deferred_persist = persist_records
                    processed_capture = _ProcessedSiteAiCapture(
                        record_count=len(records),
                        requires_public_settlement=isolated_trial,
                        trial_schema=trial_schema,
                        trial_records=trial_records,
                        deferred_persist=deferred_persist,
                        trial_artifacts=trial_artifacts,
                    )
                    if not isolated_trial:
                        self._finalize_site_ai_success(
                            execution_db,
                            result=internal_result,
                            package=package,
                            stage=stage,
                            record_count=len(records),
                            saved_record_count=saved_record_count,
                        )
                    return CaptureRecordWriteReceipt(
                        evidence=dict(internal_result.result or {}),
                        record_count=len(records),
                        saved_record_count=saved_record_count,
                        record_identities=tuple(persisted_records),
                    )

                execution_kwargs["capture_record_writer"] = write_capture_record
                result = self._execute_with_script(
                    execution_db,
                    url=url,
                    script_id=script.id,
                    script_path=script.script_path,
                    is_trial=stage == STAGING_STAGE,
                    trial_run_id=trial.id if trial is not None else None,
                    **execution_kwargs,
                )
                if processed_capture is None:
                    raise SiteAiPlatformPersistenceError(
                        "script executor did not invoke the Site-AI record writer"
                    )
            record_count = processed_capture.record_count
            if processed_capture.requires_public_settlement:
                if stage != STAGING_STAGE or trial is None:
                    raise SiteAiPlatformPersistenceError(
                        "only an isolated staging capture may require public settlement"
                    )
                with _public_persistence_savepoint(db):
                    trial_records = processed_capture.trial_records
                    trial_schema = processed_capture.trial_schema
                    if trial_records is None or trial_schema is None:
                        raise SiteAiPlatformPersistenceError(
                            "isolated staging capture lost its record settlement identity"
                        )
                    # Serialize public settlement before reading the committed
                    # trial rows. A newer trial writer may commit first, but an
                    # older execution can then only fail its content proof; it
                    # cannot publish stale records after the newer settlement.
                    self._record_site_ai_success(
                        db,
                        result=result,
                        stage=stage,
                        trial=trial,
                        identity=governance_identity,
                    )
                    records = _load_trial_records(
                        db,
                        schema=trial_schema,
                        identities=trial_records,
                    )
                    (
                        records,
                        public_payload,
                        public_artifact_receipts,
                    ) = _promote_trial_output_to_public(
                        db,
                        snapshots=processed_capture.trial_artifacts,
                        records=records,
                        payload=dict(result.result or {}),
                    )
                    result.result = public_payload
                    persisted_records = _persist_site_ai_records(
                        db,
                        url=url,
                        package=package,
                        contract=contract,
                        records=records,
                        persist=processed_capture.deferred_persist,
                        stage=stage,
                        staging_run_id=package.staging_run_id or "",
                        script_id=script.id,
                    )
                    saved_record_count = len(persisted_records)
                    self._finalize_site_ai_success(
                        db,
                        result=result,
                        package=package,
                        stage=stage,
                        record_count=record_count,
                        saved_record_count=saved_record_count,
                    )
                    verify_artifact_persistence_identities(
                        db,
                        public_artifact_receipts,
                    )
                try:
                    db.commit()
                except Exception as exc:
                    success_commit_failed = True
                    _raise_public_commit_failure(db, exc)
            elif isinstance(db, Session) and db.in_transaction():
                raise SiteAiPlatformPersistenceError(
                    "script executor returned without settling the shared root transaction"
                )
            if stage == STAGING_STAGE and trial is not None:
                return TrialCapturedResult(
                    package_id=package_id,
                    trial_run_id=int(trial_run_id),
                )
            return result
        except (CaptureDeferred, RateLimitDeferred):
            # Capacity denied the next ladder transport attempt. A replayable
            # GET may already have completed an earlier tier, or capture policy
            # may have deferred before transport. Both are scheduler outcomes,
            # never evidence that package code should be frozen.
            db.rollback()
            raise
        except Exception as exc:
            if success_commit_failed:
                # A failed success commit is a storage/transaction failure,
                # not evidence that authored package logic is bad.  The
                # rollback above must remain the final database mutation.
                raise
            if _is_non_package_failure(exc):
                # Platform persistence/consistency, storage and transport
                # failures are never evidence against authored package logic.
                db.rollback()
                raise
            if stage == STAGING_STAGE and trial is not None:
                package_id = int(package.id)
                trial_run_id = int(trial.id)
                raw_evidence = getattr(exc, "evidence", None)
                evidence = (
                    dict(raw_evidence)
                    if isinstance(raw_evidence, dict)
                    else {"error": str(exc)[:500]}
                )
                _commit_trial_failure_governance(
                    db,
                    identity=governance_identity,
                    failure=exc,
                )
                raise TrialExecutionError(
                    package_id=package_id,
                    trial_run_id=trial_run_id,
                    url=url,
                    error_kind=str(getattr(exc, "failure_kind", type(exc).__name__)),
                    evidence=evidence,
                    failure_message=str(exc)[:1000],
                ) from exc
            _commit_production_failure_governance(
                db,
                identity=governance_identity,
                failure=exc,
            )
            raise

    def _record_site_ai_success(
        self,
        db: Session,
        *,
        result: ScriptExecutionResult,
        stage: str,
        trial: SiteAiTrialRun | None,
        identity: PackageGovernanceIdentity | TrialGovernanceIdentity | None,
    ) -> None:
        """Lock governance before dependent record writes join the commit."""

        if stage == STAGING_STAGE:
            if trial is None or not isinstance(identity, TrialGovernanceIdentity):
                raise SiteAiPlatformPersistenceError(
                    "site AI staging success has no trial governance identity"
                )
            _run_platform_operation(
                "record trial success",
                lambda: record_trial_success(
                    db,
                    identity=identity,
                ),
            )
            result.trial_run_id = int(trial.id)
        elif stage == PRODUCTION_STAGE:
            if not isinstance(identity, PackageGovernanceIdentity):
                raise SiteAiPlatformPersistenceError(
                    "site AI production success has no package governance identity"
                )
            _run_platform_operation(
                "record production success",
                lambda: record_production_success(db, identity=identity),
            )
        else:
            raise SiteAiPlatformPersistenceError(
                f"unsupported Site-AI settlement stage: {stage!r}"
            )

    def _finalize_site_ai_success(
        self,
        db: Session,
        *,
        result: ScriptExecutionResult,
        package: SiteAiPackage,
        stage: str,
        record_count: int,
        saved_record_count: int,
    ) -> None:
        """Review persisted records and project the result before commit."""

        if (
            stage == PRODUCTION_STAGE
            and (package.review_checkpoint_json or {}).get("action") == "llm_review_due"
        ):
            _run_platform_operation(
                "run production review",
                lambda: run_due_production_review(
                    db,
                    package=package,
                    review_runner=self._production_review_runner,
                ),
            )
        public_result = site_ai_public_result(
            result.result or {},
            record_count=record_count,
            package=package,
            stage=stage,
            saved_record_count=saved_record_count,
            capture_kind=result.capture_kind,
            capture_id=result.capture_id,
        )
        result.result = public_result
        result.saved_record_count = saved_record_count

    def trial_context(self, db: Session, *, package: SiteAiPackage, trial: Any):
        bind = db.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return nullcontext()
        staging = RoutePackageTrialStaging()
        schema = staging.schema_name(package.id, trial.id)
        staging.prepare_trial_schema(db, schema)
        return staging.execution_context(db, schema)

    def route_package_script(
        self,
        db: Session,
        *,
        package: SiteAiPackage,
        url: str,
        stage: str,
    ) -> SiteAiRouteSelection:
        if stage == PRODUCTION_STAGE and package.script_id is not None:
            from webarchiver.application.plan_process import package_route_read_guard

            with package_route_read_guard(
                Path(package.package_path),
                int(package.script_id),
                db=db,
            ):
                return self._route_package_script_unlocked(
                    db,
                    package=package,
                    url=url,
                    stage=stage,
                )
        return self._route_package_script_unlocked(
            db,
            package=package,
            url=url,
            stage=stage,
        )

    def _route_package_script_unlocked(
        self,
        db: Session,
        *,
        package: SiteAiPackage,
        url: str,
        stage: str,
    ) -> SiteAiRouteSelection:
        router_path = str(Path(package.package_path) / "router.py")
        router_mod = self._load_script_module(router_path)
        route_url = getattr(router_mod, "route_url", None)
        if not callable(route_url):
            raise ScriptNotFoundError("site AI package router.py must define route_url")
        script_path = route_url(url)
        assert_route_resolved(url, script_path)
        package_root = Path(package.package_path).resolve(strict=False)
        resolved_path = _resolve_routed_script_path(package_root, script_path)
        try:
            resolved_path.relative_to(package_root)
        except ValueError:
            raise SiteAiAssertionError(
                "site AI router selected a script outside the package",
                failure_kind="unknown_route",
                evidence={"url": url, "status": "unrouted", "script_path": str(script_path)},
            )
        if resolved_path.suffix != ".py":
            raise SiteAiAssertionError(
                "site AI router selected a non-Python script",
                failure_kind="unknown_route",
                evidence={"url": url, "status": "unrouted", "script_path": str(script_path)},
            )
        try:
            crawler = manifest_crawler_for_script(package_root, resolved_path)
            script = registered_crawler_for_manifest(
                db,
                package_dir=package_root,
                crawler=crawler,
            )
        except SitePackageError as exc:
            raise SiteAiAssertionError(
                str(exc),
                failure_kind="unknown_route",
                evidence={"url": url, "status": "unrouted", "script_path": str(script_path)},
            ) from exc
        if stage == PRODUCTION_STAGE:
            if script.status != ScriptStatus.ACTIVE or not script.is_active:
                raise SiteAiAssertionError(
                    "site AI production router selected an inactive crawler",
                    failure_kind="unknown_route",
                    evidence={"url": url, "script_id": script.id, "script_path": script.script_path},
                )
        return SiteAiRouteSelection(route_name=resolved_path.stem, script=script)


def store_site_ai_result(
    db: Session,
    *,
    url: str,
    package: SiteAiPackage,
    contract: Any,
    result: ScriptExecutionResult,
    stage: str,
    staging_run_id: str,
    route_name: str,
    script_id: int,
    script_path: str,
    artifact_storage_factory: Callable[[], Any] = build_artifact_storage,
) -> list[dict[str, Any]]:
    _ = route_name
    records, persist_records, trial_artifacts = _validated_site_ai_records(
        db,
        url=url,
        package=package,
        contract=contract,
        result=result,
        stage=stage,
        script_id=script_id,
        script_path=script_path,
        artifact_storage_factory=artifact_storage_factory,
    )
    if trial_artifacts:
        raise SiteAiAssertionError(
            "trial artifacts must cross the public persistence boundary via execute_package",
            failure_kind="record_assert_fail",
        )
    _persist_site_ai_records(
        db,
        url=url,
        package=package,
        contract=contract,
        records=records,
        persist=persist_records,
        stage=stage,
        staging_run_id=staging_run_id,
        script_id=script_id,
    )
    return records


def _validated_site_ai_records(
    db: Session,
    *,
    url: str,
    package: SiteAiPackage,
    contract: Any,
    result: ScriptExecutionResult,
    stage: str,
    script_id: int,
    script_path: str,
    artifact_storage_factory: Callable[[], Any],
    stored_artifact_ids: tuple[int, ...] = (),
) -> tuple[list[dict[str, Any]], bool, tuple[TrialArtifactSnapshot, ...]]:
    payload = dict(result.result or {})
    result.result = payload
    records: list[dict[str, Any]] | None = None
    if contract.record_identity.url_to_record_cardinality != "none":
        records = record_views_from_result(payload, url=url)
        # Bound authored references before the Capture assertion performs its
        # fixed database and storage reads. Platform enrichment is checked
        # again below after it adds trusted source provenance.
        _validated_artifact_ref_summary(records)
    codec_assert = execution_assertions.assert_codec_capture(
        db,
        url=url,
        package=package,
        capture_kind=result.capture_kind,
        capture_id=result.capture_id,
        script_path=script_path,
        artifact_storage_factory=artifact_storage_factory,
    )
    if contract.record_identity.url_to_record_cardinality == "none":
        # Self-storing crawler: it persists into its own tables, so the
        # platform validates by rendering the URL back out of that storage.
        payload.pop("record_view", None)
        payload.pop("saved_records", None)
        result.result = payload
        render_site_package_url(package.package_path, url, db=db, stage=stage)
        return [], False, ()
    if records is None:  # pragma: no cover - cardinality branch proves this
        raise SiteAiPlatformPersistenceError(
            "record-producing contract lost its bounded record input"
        )
    payload.pop("record_view", None)
    payload.pop("saved_records", None)
    result.result = payload
    if isinstance(codec_assert, dict):
        runtime_enrichment_fields, codec_owned_fields = (
            _contract_record_field_sources(contract)
        )
        records = execution_assertions.records_with_codec_extraction(
            records,
            codec_assert,
            db=db,
            payload=payload,
            url=url,
            script_id=script_id,
            runtime_enrichment_fields=runtime_enrichment_fields,
            codec_owned_fields=codec_owned_fields,
            contract=contract,
        )
    if not records:
        raise SiteAiAssertionError(
            "site AI script produced no record_view rows",
            failure_kind="record_assert_fail",
            evidence={"url": url, "package_id": package.id},
        )
    platform_artifact_identities = set()
    if isinstance(db, Session):
        provenance = _trusted_capture_provenance(
            db,
            result=result,
            url=url,
            package_id=package.id,
        )
        source_capture_ref = source_capture_artifact_ref(
            artifact_id=provenance.artifact_id,
            capture_kind=provenance.capture_kind,
            content_type=provenance.content_type,
        ).to_json()
        source_capture_identity = artifact_reference_identity(source_capture_ref)
        if source_capture_identity is None:  # pragma: no cover - constructor proves it
            raise SiteAiPlatformPersistenceError(
                "platform generated an invalid source Capture Artifact reference"
            )
        platform_artifact_identities.add(source_capture_identity)
        for record in records:
            # Capture metadata is platform-owned. Never trust an authored
            # source URL, clock, capture id, or raw-source Artifact copied from
            # page content.
            record["source_url"] = provenance.source_url
            record["crawl_time"] = provenance.crawl_time
            record["source_capture_id"] = int(result.capture_id)
            record["artifact_refs"] = _artifact_refs_with_source_capture(
                record.get("artifact_refs"),
                source_capture_ref=source_capture_ref,
            )
    if isinstance(codec_assert, dict):
        execution_assertions.assert_codec_result(
            codec_assert,
            url=url,
            package=package,
            capture={
                "capture_kind": result.capture_kind,
                "capture_id": result.capture_id,
                "artifact_id": execution_assertions.artifact_id_from_ref(
                    payload.get("artifact_id"),
                    db=db,
                ),
            },
        )
    artifact_ref_summary = _validated_artifact_ref_summary(records)
    artifact_rows = _locked_artifact_reference_rows(
        db,
        artifact_ref_summary.identities,
    )
    missing_artifact_refs = artifact_ref_summary.identities.difference(artifact_rows)
    missing_platform_refs = missing_artifact_refs & platform_artifact_identities
    if missing_platform_refs:
        raise SiteAiArtifactIntegrityError(
            "the primary Capture Artifact disappeared or became inactive during "
            "record validation"
        )
    if missing_artifact_refs:
        raise SiteAiAssertionError(
            "record_view references missing artifacts",
            failure_kind="record_assert_fail",
            evidence={
                "missing_artifact_ref_count": len(missing_artifact_refs),
            },
        )

    resolved_artifacts = _ResolvedArtifactReferences(
        summary=artifact_ref_summary,
        rows=artifact_rows,
    )
    rows_by_id = {int(row.id): row for row in artifact_rows.values()}
    allowed_artifact_ids = set(stored_artifact_ids)
    unproved_authored_artifacts = {
        int(row.id)
        for identity, row in artifact_rows.items()
        if identity not in platform_artifact_identities
        and int(row.id) not in allowed_artifact_ids
    }
    if unproved_authored_artifacts:
        raise SiteAiAssertionError(
            "record_view references an Artifact outside this script transaction",
            failure_kind="record_assert_fail",
            evidence={
                "unproved_artifact_ref_count": len(unproved_authored_artifacts),
            },
        )
    isolated_trial = current_trial_schema() is not None
    trial_artifacts = (
        _snapshot_trial_artifacts(
            db,
            records=records,
            artifact_storage_factory=artifact_storage_factory,
            resolved=resolved_artifacts,
        )
        if isolated_trial
        else ()
    )
    if not isolated_trial:
        _verified_artifact_storage(
            rows_by_id,
            artifact_storage_factory=artifact_storage_factory,
        )

    def artifact_ref_exists(ref: object) -> bool:
        identity = artifact_reference_identity(ref)
        return identity is not None and identity in artifact_rows

    codec_quality = execution_assertions.codec_quality(codec_assert) if isinstance(codec_assert, dict) else None
    for record in records:
        if codec_quality:
            record["_codec_quality"] = codec_quality
        assert_artifact_refs(
            record,
            contract,
            artifact_exists=artifact_ref_exists,
        )
    return records, True, trial_artifacts


def _validated_artifact_ref_summary(
    records: list[dict[str, Any]],
) -> ArtifactReferenceSummary:
    _assert_artifact_ref_roots(records)
    try:
        summary = summarize_artifact_refs(
            record.get("artifact_refs") for record in records
        )
    except ArtifactReferenceLimitError as exc:
        raise SiteAiAssertionError(
            str(exc),
            failure_kind="record_assert_fail",
        ) from exc
    if summary.invalid_count:
        raise SiteAiAssertionError(
            "record_view contains invalid artifact references",
            failure_kind="record_assert_fail",
            evidence={"invalid_artifact_ref_count": summary.invalid_count},
        )
    return summary


def _assert_artifact_ref_roots(records: list[dict[str, Any]]) -> None:
    for record in records:
        refs = record.get("artifact_refs")
        if refs is not None and not isinstance(refs, (list, tuple, dict)):
            raise SiteAiAssertionError(
                "record_view artifact_refs must be a list or object",
                failure_kind="record_assert_fail",
            )


def _artifact_refs_with_source_capture(
    refs: object,
    *,
    source_capture_ref: dict[str, object],
) -> dict[str, object]:
    if refs is None:
        normalized: dict[str, object] = {}
    elif isinstance(refs, dict):
        normalized = dict(refs)
    elif isinstance(refs, (list, tuple)):
        normalized = {"items": list(refs)}
    else:
        raise SiteAiAssertionError(
            "record_view artifact_refs must be a list or object",
            failure_kind="record_assert_fail",
        )
    normalized[SOURCE_CAPTURE_REF_KEY] = dict(source_capture_ref)
    return normalized


def _trusted_capture_provenance(
    db: Session,
    *,
    result: ScriptExecutionResult,
    url: str,
    package_id: int,
) -> _TrustedCaptureProvenance:
    capture_kind = str(result.capture_kind or "").strip().casefold()
    capture_id = result.capture_id
    capture_model = (
        GetCapture
        if capture_kind == "get"
        else PostCapture
        if capture_kind == "post"
        else None
    )
    capture = None
    if capture_model is not None and _is_positive_int(capture_id):
        capture = (
            db.query(capture_model)
            .filter(
                capture_model.id == int(capture_id),
                capture_model.is_deleted.is_(False),
            )
            .one_or_none()
        )
    if capture is None:
        raise SiteAiAssertionError(
            "site AI record requires its stored primary capture",
            failure_kind="record_assert_fail",
            evidence={
                "url": url,
                "package_id": package_id,
                "capture_kind": capture_kind or None,
                "capture_id": capture_id,
                "status": "record_capture_missing",
            },
        )

    artifact_field = (
        "artifact_id" if capture_model is GetCapture else "response_artifact_id"
    )
    artifact_id = getattr(capture, artifact_field, None)
    capture_status = getattr(capture, "status", None)
    capture_status_value = getattr(capture_status, "value", capture_status)
    http_status = getattr(capture, "http_status", None)
    http_succeeded = (
        isinstance(http_status, int)
        and not isinstance(http_status, bool)
        and 200 <= http_status < 300
    )
    if capture_status in {CaptureStatus.CHALLENGED, CaptureStatus.BLOCKED}:
        raise SiteAiAssertionError(
            "site AI primary capture was blocked by an anti-bot challenge",
            failure_kind="challenge_blocked",
            evidence={
                "url": url,
                "package_id": package_id,
                "capture_kind": capture_kind,
                "capture_id": int(capture_id),
                "status": "record_capture_transport_blocked",
                "capture_status": capture_status_value,
                "http_status": http_status,
            },
        )
    if (
        capture_status != CaptureStatus.COMPLETED
        or not http_succeeded
        or not _is_positive_int(artifact_id)
    ):
        raise SiteAiAssertionError(
            "site AI record requires a successful primary capture",
            failure_kind="record_assert_fail",
            evidence={
                "url": url,
                "package_id": package_id,
                "capture_kind": capture_kind,
                "capture_id": int(capture_id),
                "status": "record_capture_unsuccessful",
                "capture_status": capture_status_value,
                "http_status": http_status,
                "artifact_field": artifact_field,
                "artifact_id": artifact_id,
            },
        )

    finished_at = getattr(capture, "finished_at", None)
    if not isinstance(finished_at, datetime):
        raise SiteAiAssertionError(
            "site AI record capture is missing finished_at",
            failure_kind="record_assert_fail",
            evidence={
                "url": url,
                "package_id": package_id,
                "capture_kind": capture_kind,
                "capture_id": int(capture_id),
                "status": "record_capture_finished_at_missing",
            },
        )
    normalized = (
        finished_at.replace(tzinfo=UTC)
        if finished_at.tzinfo is None
        else finished_at.astimezone(UTC)
    )
    source_url = str(getattr(capture, "final_url", None) or url).strip()
    return _TrustedCaptureProvenance(
        source_url=source_url,
        crawl_time=unix_seconds(normalized),
        artifact_id=int(artifact_id),
        capture_kind=capture_kind,
        content_type=execution_assertions.capture_content_type(db, capture)
        or "text/html",
    )


def _contract_record_field_sources(
    contract: Any,
) -> tuple[list[str], list[str]]:
    """Return runtime-owned and codec-owned flat schema fields."""

    runtime_fields = {
        str(field)
        for field in getattr(
            getattr(contract, "runtime_enrichment", None),
            "fields",
            (),
        )
    }
    schema = getattr(contract, "record_schema", None)
    forms = getattr(schema, "oneof_forms", None)
    schemas = list(forms.values()) if isinstance(forms, dict) else [schema]
    declared: set[str] = set()
    for record_schema in schemas:
        if record_schema is None:
            continue
        declared.update(
            str(field)
            for field in getattr(record_schema, "required_fields", ())
        )
        declared.update(
            str(field)
            for field in getattr(record_schema, "optional_fields", ())
        )
    codec_fields = declared - runtime_fields - {"source_url", "form"}
    return sorted(runtime_fields), sorted(codec_fields)


_TRIAL_LOCAL_PAYLOAD_KEYS = frozenset(
    {
        "capture_kind",
        "capture_id",
        "url_id",
        "request_body_id",
        "request_content_type_code",
    }
)


def _snapshot_trial_artifacts(
    db: Session,
    *,
    records: list[dict[str, Any]],
    artifact_storage_factory: Callable[[], Any],
    resolved: _ResolvedArtifactReferences | None = None,
) -> tuple[TrialArtifactSnapshot, ...]:
    if resolved is None:
        _assert_artifact_ref_roots(records)
        try:
            summary = summarize_artifact_refs(
                record.get("artifact_refs") for record in records
            )
        except ArtifactReferenceLimitError as exc:
            raise SiteAiAssertionError(
                "trial result references too many artifacts",
                failure_kind="record_assert_fail",
                evidence={"artifact_reference_limit": str(exc)},
            ) from exc
        if summary.invalid_count:
            raise SiteAiAssertionError(
                "trial result contains invalid artifact references",
                failure_kind="record_assert_fail",
                evidence={"invalid_artifact_ref_count": summary.invalid_count},
            )
        artifact_rows = _locked_artifact_reference_rows(db, summary.identities)
        missing = summary.identities.difference(artifact_rows)
        if missing:
            raise SiteAiAssertionError(
                "trial result references missing, inactive, ambiguous, or "
                "mismatched Artifacts",
                failure_kind="record_assert_fail",
                evidence={"missing_artifact_ref_count": len(missing)},
            )
        resolved = _ResolvedArtifactReferences(summary=summary, rows=artifact_rows)

    rows_by_id = {int(row.id): row for row in resolved.rows.values()}
    if not rows_by_id:
        return ()
    if len(rows_by_id) > _MAX_TRIAL_ARTIFACT_COUNT:
        raise SiteAiAssertionError(
            "trial result references too many artifacts",
            failure_kind="record_assert_fail",
            evidence={
                "artifact_count": len(rows_by_id),
                "artifact_count_limit": _MAX_TRIAL_ARTIFACT_COUNT,
            },
        )
    sizes_by_id: dict[int, int] = {}
    total_bytes = 0
    for artifact_id, row in rows_by_id.items():
        size_bytes = _artifact_size_bytes(row)
        sizes_by_id[artifact_id] = size_bytes
        if size_bytes > _MAX_TRIAL_ARTIFACT_BYTES_PER_ITEM:
            raise SiteAiAssertionError(
                "trial artifact exceeds the promotion size limit",
                failure_kind="record_assert_fail",
                evidence={
                    "artifact_id": int(row.id),
                    "size_bytes": size_bytes,
                    "size_bytes_limit": _MAX_TRIAL_ARTIFACT_BYTES_PER_ITEM,
                },
            )
        total_bytes += size_bytes
        if total_bytes > _MAX_TRIAL_ARTIFACT_TOTAL_BYTES:
            raise SiteAiAssertionError(
                "trial artifacts exceed the total promotion size limit",
                failure_kind="record_assert_fail",
                evidence={
                    "artifact_count": len(rows_by_id),
                    "total_size_bytes": total_bytes,
                    "total_size_bytes_limit": _MAX_TRIAL_ARTIFACT_TOTAL_BYTES,
                },
            )
    storage = _verified_artifact_storage(
        rows_by_id,
        artifact_storage_factory=artifact_storage_factory,
    )
    return tuple(
        TrialArtifactSnapshot(
            artifact_id=artifact_id,
            storage_path=row.storage_path,
            size_bytes=sizes_by_id[artifact_id],
            content_hash=str(row.content_hash),
            storage=storage,
        )
        for artifact_id, row in sorted(rows_by_id.items())
    )


def _verified_artifact_storage(
    rows_by_id: dict[int, Artifact],
    *,
    artifact_storage_factory: Callable[[], Any],
) -> Any | None:
    if not rows_by_id:
        return None
    try:
        storage = artifact_storage_factory()
    except Exception as exc:
        raise SiteAiArtifactIntegrityError(
            "Artifact storage is unavailable during record validation"
    ) from exc
    for artifact_id, row in sorted(rows_by_id.items()):
        expected_size = _artifact_size_bytes(row)
        try:
            data = storage.get_bytes(row.storage_path)
        except Exception as exc:
            raise SiteAiArtifactIntegrityError(
                "referenced Artifact bytes are unavailable: "
                f"artifact_id={artifact_id}"
            ) from exc
        if (
            not isinstance(data, bytes)
            or len(data) != expected_size
            or xxhash.xxh3_128_hexdigest(data)
            != str(row.content_hash).casefold()
        ):
            raise SiteAiArtifactIntegrityError(
                "referenced Artifact bytes failed integrity validation: "
                f"artifact_id={artifact_id}"
            )
    return storage


def _artifact_size_bytes(row: Artifact) -> int:
    size_bytes = row.size_bytes
    if (
        isinstance(size_bytes, bool)
        or not isinstance(size_bytes, int)
        or size_bytes < 0
    ):
        raise SiteAiArtifactIntegrityError(
            "referenced Artifact has invalid size metadata: "
            f"artifact_id={row.id}"
        )
    return size_bytes


def _promote_trial_output_to_public(
    db: Session,
    *,
    snapshots: tuple[TrialArtifactSnapshot, ...],
    records: list[dict[str, Any]],
    payload: dict[str, object],
) -> tuple[
    list[dict[str, Any]],
    dict[str, object],
    tuple[ArtifactPersistenceIdentity, ...],
]:
    if current_trial_schema() is not None:
        raise RuntimeError("trial artifacts can only be promoted after leaving the trial context")
    artifact_ids: dict[int, int] = {}
    storage_paths: dict[str, str] = {}
    receipts: list[ArtifactPersistenceIdentity] = []
    for snapshot in snapshots:
        data = _validated_trial_snapshot_bytes(snapshot)
        public_artifact = store_artifact(db, data, None)
        receipts.append(artifact_persistence_identity(public_artifact))
        artifact_ids[snapshot.artifact_id] = int(public_artifact.id)
        storage_paths[snapshot.storage_path] = public_artifact.storage_path
    if snapshots:
        db.flush()
    public_records: list[dict[str, Any]] = []
    for record in records:
        rewritten = _rewrite_record_artifact_refs(
            record,
            artifact_ids=artifact_ids,
            storage_paths=storage_paths,
        )
        # The isolated capture rows are deliberately not promoted into
        # the public schema. Keeping their numeric id would create either a
        # dangling provenance claim or, after an id collision, a false one.
        rewritten.pop("source_capture_id", None)
        public_records.append(rewritten)
    public_payload = dict(payload)
    for key in _TRIAL_LOCAL_PAYLOAD_KEYS:
        public_payload.pop(key, None)
    for key in ARTIFACT_ID_REF_KEYS:
        value = public_payload.get(key)
        if _is_positive_int(value) and int(value) in artifact_ids:
            public_payload[key] = artifact_ids[int(value)]
        else:
            public_payload.pop(key, None)
    if isinstance(payload.get("record_view"), dict) and public_records:
        public_payload["record_view"] = public_records[0]
    if isinstance(payload.get("saved_records"), list):
        public_payload["saved_records"] = public_records
    return public_records, public_payload, tuple(receipts)


def _validated_trial_snapshot_bytes(snapshot: TrialArtifactSnapshot) -> bytes:
    try:
        data = snapshot.storage.get_bytes(snapshot.storage_path)
    except Exception as exc:
        raise SiteAiArtifactIntegrityError(
            "trial artifact bytes are unavailable during promotion: "
            f"artifact_id={snapshot.artifact_id}"
        ) from exc
    if not isinstance(data, bytes):
        raise SiteAiArtifactIntegrityError(
            "trial artifact storage returned non-bytes during promotion: "
            f"artifact_id={snapshot.artifact_id}"
        )
    content_hash = xxhash.xxh3_128_hexdigest(data)
    if (
        len(data) != snapshot.size_bytes
        or content_hash != snapshot.content_hash.casefold()
    ):
        raise SiteAiArtifactIntegrityError(
            "trial artifact changed before public promotion: "
            f"artifact_id={snapshot.artifact_id}"
        )
    return data


def _rewrite_record_artifact_refs(
    record: dict[str, Any],
    *,
    artifact_ids: dict[int, int],
    storage_paths: dict[str, str],
) -> dict[str, Any]:
    rewritten = dict(record)
    refs = record.get("artifact_refs")
    if isinstance(refs, dict):
        rewritten["artifact_refs"] = {
            key: _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
            for key, value in refs.items()
        }
    elif isinstance(refs, list):
        rewritten["artifact_refs"] = [
            _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
            for value in refs
        ]
    elif isinstance(refs, tuple):
        rewritten["artifact_refs"] = tuple(
            _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
            for value in refs
        )
    return rewritten


def _rewrite_artifact_ref(
    ref: Any,
    *,
    artifact_ids: dict[int, int],
    storage_paths: dict[str, str],
) -> Any:
    if _is_positive_int(ref):
        artifact_id = int(ref)
        if artifact_id not in artifact_ids:
            raise SiteAiAssertionError(
                "trial artifact id was not promoted",
                failure_kind="record_assert_fail",
                evidence={"artifact_id": artifact_id},
            )
        return artifact_ids[artifact_id]
    if isinstance(ref, str) and ref.startswith("artifact-pack://"):
        if ref not in storage_paths:
            raise SiteAiAssertionError(
                "trial artifact storage path was not promoted",
                failure_kind="record_assert_fail",
                evidence={"storage_path": ref},
            )
        return storage_paths[ref]
    if isinstance(ref, list):
        return [
            _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
            for value in ref
        ]
    if isinstance(ref, tuple):
        return tuple(
            _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
            for value in ref
        )
    if not isinstance(ref, dict):
        return ref
    if not is_artifact_ref_mapping(ref):
        return {
            key: _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
            for key, value in ref.items()
        }
    rewritten = dict(ref)
    for raw_key, value in ref.items():
        key = str(raw_key)
        if key in ARTIFACT_ID_REF_KEYS and _is_positive_int(value):
            artifact_id = int(value)
            if artifact_id not in artifact_ids:
                raise SiteAiAssertionError(
                    "trial artifact id was not promoted",
                    failure_kind="record_assert_fail",
                    evidence={"artifact_id": artifact_id},
                )
            rewritten[raw_key] = artifact_ids[artifact_id]
        elif (
            key in ARTIFACT_STORAGE_REF_KEYS
            and isinstance(value, str)
            and value.startswith("artifact-pack://")
        ):
            if value not in storage_paths:
                raise SiteAiAssertionError(
                    "trial artifact storage path was not promoted",
                    failure_kind="record_assert_fail",
                    evidence={"storage_path": value},
                )
            rewritten[raw_key] = storage_paths[value]
        elif is_nested_artifact_ref_value(value):
            rewritten[raw_key] = _rewrite_artifact_ref(
                value,
                artifact_ids=artifact_ids,
                storage_paths=storage_paths,
            )
    return rewritten


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _load_trial_records(
    db: Session,
    *,
    schema: str,
    identities: tuple[RecordPersistenceIdentity, ...],
) -> list[dict[str, Any]]:
    if not identities:
        return []
    expected = {identity.row_id: identity for identity in identities}
    if len(expected) != len(identities):
        raise ScriptRecordPersistenceError(
            "trial record settlement contains duplicate row identities"
        )
    staging = RoutePackageTrialStaging()
    with staging.execution_context(db, schema) as trial_db:
        rows = (
            trial_db.query(SiteAiRecordView)
            .filter(
                SiteAiRecordView.id.in_(expected),
                SiteAiRecordView.is_deleted.is_(False),
            )
            .populate_existing()
            .all()
        )
        by_id = {int(row.id): row for row in rows}
        if set(by_id) != set(expected):
            raise ScriptRecordPersistenceError(
                "trial record settlement is missing a persisted row"
            )
        records: list[dict[str, Any]] = []
        for identity in identities:
            row = by_id[identity.row_id]
            if record_persistence_identity(row) != identity:
                raise ScriptRecordPersistenceError(
                    "trial record changed before public settlement"
                )
            if not isinstance(row.record_json, dict):
                raise ScriptRecordPersistenceError(
                    "trial record contains invalid persisted JSON"
                )
            records.append(dict(row.record_json))
        return records


_NON_PACKAGE_FAILURE_STATUSES = frozenset(
    {
        "codec_artifact_missing",
        "record_capture_missing",
        "record_capture_unsuccessful",
        "record_capture_finished_at_missing",
        "record_capture_transport_blocked",
    }
)
_NON_PACKAGE_FAILURE_KINDS = frozenset({"challenge_blocked"})


def _is_non_package_failure(exc: BaseException) -> bool:
    """Classify failures that must rollback and bypass package governance.

    Package routing, extraction, schema and render assertions may freeze or
    reject authored code.  Database, Artifact, Replay, transport and internal
    governance failures are platform state: treating them as package evidence
    would both hide the outage and incorrectly freeze a healthy package.
    """

    if is_non_durable_platform_failure(exc):
        return True
    for current in iter_exception_graph(exc):
        evidence = getattr(current, "evidence", None)
        status = evidence.get("status") if isinstance(evidence, dict) else None
        failure_kind = getattr(current, "failure_kind", None)
        if (
            status in _NON_PACKAGE_FAILURE_STATUSES
            or failure_kind in _NON_PACKAGE_FAILURE_KINDS
        ):
            return True
    return False


def _run_platform_operation(operation: str, callback: Callable[[], Any]) -> Any:
    """Make a known platform/governance callback fail through classification."""

    try:
        return callback()
    except Exception as exc:
        if _is_non_package_failure(exc):
            raise
        raise SiteAiPlatformPersistenceError(
            f"site AI platform operation failed: {operation}"
        ) from exc


def _public_persistence_savepoint(db: Any):
    begin_nested = getattr(db, "begin_nested", None)
    if isinstance(db, Session):
        return fail_closed_savepoint(db)
    return begin_nested() if callable(begin_nested) else nullcontext()


def _raise_public_commit_failure(db: Session, failure: Exception) -> NoReturn:
    try:
        db.rollback()
    except BaseException as rollback_error:
        raise SiteAiPlatformPersistenceError(
            "site AI public settlement commit failed and rollback was uncertain"
        ) from BaseExceptionGroup(
            "site AI public settlement commit and rollback both failed",
            [failure, rollback_error],
        )
    if is_non_durable_platform_failure(failure):
        raise failure
    raise SiteAiPlatformPersistenceError(
        "site AI public settlement commit failed"
    ) from failure


def _commit_trial_failure_governance(
    db: Session,
    *,
    identity: PackageGovernanceIdentity | TrialGovernanceIdentity | None,
    failure: Exception,
) -> None:
    """Persist failure governance in a clean transaction.

    Record validation can fail after record rows were flushed.  Committing the
    freeze in that same transaction would also commit those rejected rows, so
    rollback must happen before package/trial state is reloaded and mutated.
    """

    if not isinstance(identity, TrialGovernanceIdentity):
        raise SiteAiPlatformPersistenceError(
            "site AI trial failure has no governance identity"
        )
    db.rollback()
    try:
        record_trial_failure(db, identity=identity, failure=failure)
        db.commit()
    except Exception:
        db.rollback()
        raise


def _commit_production_failure_governance(
    db: Session,
    *,
    identity: PackageGovernanceIdentity | TrialGovernanceIdentity | None,
    failure: Exception,
) -> None:
    """Rollback rejected records, then durably freeze the production package."""

    if not isinstance(identity, PackageGovernanceIdentity):
        raise SiteAiPlatformPersistenceError(
            "site AI production failure has no governance identity"
        )
    db.rollback()
    try:
        freeze_package_for_failure(db, identity=identity, failure=failure)
        db.commit()
    except Exception:
        db.rollback()
        raise


def _persist_site_ai_records(
    db: Session,
    *,
    url: str,
    package: SiteAiPackage,
    contract: Any,
    records: list[dict[str, Any]],
    persist: bool,
    stage: str,
    staging_run_id: str,
    script_id: int,
) -> list[RecordPersistenceIdentity]:
    if not persist:
        return []
    persisted_rows = store_record_views(
        db,
        package=package,
        contract=contract,
        records=records,
        stage=stage,
        staging_run_id=staging_run_id if stage == STAGING_STAGE else "",
        script_id=script_id,
    )
    identities = [record_persistence_identity(row) for row in persisted_rows]
    render = render_site_package_url(package.package_path, url, db=db, stage=stage)
    for record in records:
        assert_render_contains_record(render, record, contract)
    verify_record_persistence_identities(db, tuple(identities))
    return identities


def site_ai_public_result(
    payload: dict[str, object],
    *,
    record_count: int,
    saved_record_count: int,
    package: SiteAiPackage,
    stage: str,
    capture_kind: str | None,
    capture_id: int | None,
) -> dict[str, object]:
    source = dict(payload)
    # This platform-owned summary replaces any script-authored ``site_ai``
    # object before the allowlist projector sees it.
    source["site_ai"] = {
        "package_id": package.id,
        "stage": stage,
        "status": package.status,
        "record_view_count": record_count,
        "staging_run_id": package.staging_run_id if stage == STAGING_STAGE else None,
    }
    return project_capture_result(
        source,
        trusted_capture_kind=capture_kind,
        trusted_capture_id=capture_id,
        trusted_saved_record_count=saved_record_count,
    )


def approved_package_for_url(
    db: Session,
    url: str,
    *,
    extract_apex_domain_fn: Callable[[str], str],
) -> SiteAiPackage | None:
    if not isinstance(db, Session):
        return None
    apex = extract_apex_domain_fn(url)
    apex_row = (
        db.query(ApexDomain)
        .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
        .one_or_none()
    )
    if apex_row is None:
        return None
    route_script_id = route_script_id_for_apex(apex_row)
    script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
    if script is None:
        return None
    package = package_for_script(db, apex_domain_id=apex_row.id, script_id=script.id)
    if package is not None and package.status in PRODUCTION_PACKAGE_STATUSES:
        return package
    return None


def render_site_ai_package(db: Session, *, package: SiteAiPackage, url: str) -> RenderResult:
    render_db = db if isinstance(db, Session) else None
    return render_site_package_url(Path(package.package_path), url, db=render_db, stage=PRODUCTION_STAGE)


def render_stage_for_no_script() -> str:
    return PRODUCTION_STAGE


def render_site_ai_url(
    db: Session,
    *,
    url: str,
    extract_apex_domain_fn: Callable[[str], str],
) -> RenderResult:
    apex = extract_apex_domain_fn(url)
    apex_row = (
        db.query(ApexDomain)
        .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
        .one_or_none()
    )
    if apex_row is None:
        raise ScriptNotFoundError(f"Apex domain is not registered: {apex}")
    route_script_id = route_script_id_for_apex(apex_row)
    script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
    if script is None:
        raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
    package = (
        package_for_script(db, apex_domain_id=apex_row.id, script_id=script.id)
        if isinstance(db, Session)
        else None
    )
    if package is not None and package.status not in PRODUCTION_PACKAGE_STATUSES:
        raise ScriptNotFoundError(f"Apex domain has no approved site AI package: {apex}")
    if package is not None:
        return render_site_ai_package(db, package=package, url=url)
    package_dir = package_dir_from_script_path(script.script_path)
    render_db = db if isinstance(db, Session) else None
    return render_site_package_url(package_dir, url, db=render_db, stage=PRODUCTION_STAGE)


def _resolve_routed_script_path(package_root: Path, script_path: object) -> Path:
    raw = Path(str(script_path)).expanduser()
    return raw.resolve(strict=False) if raw.is_absolute() else (package_root / raw).resolve(strict=False)


__all__ = [
    "SiteAiExecutionService",
    "SiteAiRouteSelection",
    "approved_package_for_url",
    "render_site_ai_package",
    "render_stage_for_no_script",
    "render_site_ai_url",
    "site_ai_public_result",
    "store_site_ai_result",
]
