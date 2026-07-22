from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

import xxhash
from sqlalchemy.orm import Session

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
)
from webarchiver.db.session import current_trial_schema
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.site_ai import execution_assertions
from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.contracts import PRODUCTION_PACKAGE_STATUSES, RenderResult
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_crawlers import (
    manifest_crawler_for_script,
    registered_crawler_for_manifest,
)
from webarchiver.site_ai.package_governance import record_production_success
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
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.site_ai.records import (
    PRODUCTION_STAGE,
    STAGING_STAGE,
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
from webarchiver.storage.local_backend import parse_packfile_storage_key
from webarchiver.storage.shared import store_artifact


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
    data: bytes


class SiteAiExecutionService:
    def __init__(
        self,
        *,
        load_script_module_fn: Callable[[str], Any],
        execute_with_script: ExecuteWithScript,
        production_review_runner: Callable[[Session, SiteAiPackage], Any] | None = None,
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
        trial = current_trial_run(db, package) if stage == STAGING_STAGE else None
        try:
            if (
                stage == STAGING_STAGE
                and trial is not None
                and bool(capture_kwargs.get("use_worker"))
            ):
                raise SiteAiAssertionError(
                    "site AI trial execution cannot cross the worker process boundary",
                    failure_kind="trial_worker_isolation_unsupported",
                    evidence={"package_id": package.id, "trial_run_id": trial.id},
                )
            selection = self.route_package_script(db, package=package, url=url, stage=stage)
            script = selection.script
            if trial is not None:
                trial.script_id = script.id
            contract = load_template_contract(Path(package.package_path), script_path=script.script_path)
            trial_context = (
                self.trial_context(db, package=package, trial=trial)
                if stage == STAGING_STAGE and trial is not None
                else nullcontext()
            )
            with trial_context as trial_db:
                execution_db = trial_db if trial_db is not None else db
                result = self._execute_with_script(
                    execution_db,
                    url=url,
                    script_id=script.id,
                    script_path=script.script_path,
                    is_trial=stage == STAGING_STAGE,
                    trial_run_id=trial.id if trial is not None else None,
                    **capture_kwargs,
                )
                records, persist_records, trial_artifacts = _validated_site_ai_records(
                    execution_db,
                    url=url,
                    package=package,
                    contract=contract,
                    result=result,
                    stage=stage,
                    script_id=script.id,
                    script_path=script.script_path,
                    artifact_storage_factory=self._artifact_storage_factory,
                )
            if stage == STAGING_STAGE and trial is not None:
                with _public_persistence_savepoint(db):
                    if trial_artifacts:
                        records, public_payload = _promote_trial_artifacts_to_public(
                            db,
                            snapshots=trial_artifacts,
                            records=records,
                            payload=dict(result.result or {}),
                        )
                        result.result = public_payload
                    _persist_site_ai_records(
                        db,
                        url=url,
                        package=package,
                        contract=contract,
                        records=records,
                        persist=persist_records,
                        stage=stage,
                        staging_run_id=package.staging_run_id or "",
                        script_id=script.id,
                    )
                    record_trial_success(db, package=package, trial=trial)
                    result.trial_run_id = trial.id
            else:
                _persist_site_ai_records(
                    db,
                    url=url,
                    package=package,
                    contract=contract,
                    records=records,
                    persist=persist_records,
                    stage=stage,
                    staging_run_id=package.staging_run_id or "",
                    script_id=script.id,
                )
                if stage == PRODUCTION_STAGE:
                    record_production_success(db, package=package)
                    if (package.review_checkpoint_json or {}).get("action") == "llm_review_due":
                        runner = self._production_review_runner
                        if runner is None:
                            run_due_production_review(db, package=package)
                        else:
                            runner(db, package)
            result.result = site_ai_public_result(
                result.result or {},
                record_count=len(records),
                package=package,
                stage=stage,
            )
            if stage == STAGING_STAGE and trial is not None:
                return TrialCapturedResult(package_id=package.id, trial_run_id=trial.id)
            return result
        except RateLimitDeferred:
            # Capacity denied the next ladder transport attempt. A replayable
            # GET may already have completed an earlier tier, but this remains
            # a scheduler deferral rather than evidence that staging code
            # failed or that a production package should be frozen.
            raise
        except Exception as exc:
            if stage == STAGING_STAGE and trial is not None:
                record_trial_failure(db, package=package, trial=trial, failure=exc)
                raw_evidence = getattr(exc, "evidence", None)
                evidence = (
                    dict(raw_evidence)
                    if isinstance(raw_evidence, dict)
                    else {"error": str(exc)[:500]}
                )
                raise TrialExecutionError(
                    package_id=package.id,
                    trial_run_id=trial.id,
                    url=url,
                    error_kind=str(getattr(exc, "failure_kind", type(exc).__name__)),
                    evidence=evidence,
                    failure_message=str(exc)[:1000],
                ) from exc
            freeze_package_for_failure(db, package=package, failure=exc)
            raise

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
) -> tuple[list[dict[str, Any]], bool, tuple[TrialArtifactSnapshot, ...]]:
    payload = dict(result.result or {})
    assert_html = payload.pop("_site_ai_assert_html", None)
    codec_assert = payload.pop("_site_ai_codec_assert", None)
    result.result = payload
    platform_codec_assert = execution_assertions.assert_codec_capture(
        db,
        url=url,
        package=package,
        capture_kind=result.capture_kind,
        capture_id=result.capture_id,
        script_path=script_path,
        artifact_storage_factory=artifact_storage_factory,
        fallback_payload=codec_assert if isinstance(codec_assert, dict) else None,
        fallback_html=assert_html if isinstance(assert_html, str) else None,
    )
    codec_assert = platform_codec_assert or codec_assert
    if contract.record_identity.url_to_record_cardinality == "none":
        # Self-storing crawler: it persists into its own tables, so the
        # platform validates by rendering the URL back out of that storage.
        render_site_package_url(package.package_path, url, db=db, stage=stage)
        return [], False, ()
    records = record_views_from_result(payload, url=url)
    if isinstance(codec_assert, dict):
        runtime_enrichment_fields, codec_owned_fields = (
            _contract_record_field_sources(contract)
        )
        records = execution_assertions.records_with_codec_extraction(
            records,
            codec_assert,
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
    if isinstance(db, Session):
        crawl_time = _trusted_capture_crawl_time(
            db,
            result=result,
            url=url,
            package_id=package.id,
        )
        for record in records:
            # Capture metadata is platform-owned. Never trust an authored
            # script's wall clock or a crawl_time copied from page content.
            record["crawl_time"] = crawl_time
    if isinstance(codec_assert, dict):
        execution_assertions.assert_codec_result(
            codec_assert,
            url=url,
            package=package,
            capture={
                "capture_kind": result.capture_kind,
                "capture_id": result.capture_id,
                "artifact_id": execution_assertions.artifact_id_from_ref(payload.get("artifact_id")),
            },
        )
    codec_quality = execution_assertions.codec_quality(codec_assert) if isinstance(codec_assert, dict) else None
    for record in records:
        if codec_quality:
            record["_codec_quality"] = codec_quality
        assert_artifact_refs(record, contract, artifact_exists=lambda ref: execution_assertions.artifact_exists(db, ref))
    trial_artifacts = (
        _snapshot_trial_artifacts(
            db,
            records=records,
            artifact_storage_factory=artifact_storage_factory,
        )
        if current_trial_schema() is not None
        else ()
    )
    if isinstance(payload.get("record_view"), dict):
        payload["record_view"] = dict(records[0])
    if isinstance(payload.get("saved_records"), list):
        payload["saved_records"] = [dict(record) for record in records]
    result.result = payload
    return records, True, trial_artifacts


def _trusted_capture_crawl_time(
    db: Session,
    *,
    result: ScriptExecutionResult,
    url: str,
    package_id: int,
) -> str:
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
    return normalized.isoformat()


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


_ARTIFACT_ID_KEYS = frozenset({"artifact_id", "response_artifact_id"})
_ARTIFACT_STORAGE_KEYS = frozenset({"artifact_path", "storage_path"})
_TRIAL_LOCAL_ID_KEYS = frozenset({"capture_id", "request_body_id"})


def _snapshot_trial_artifacts(
    db: Session,
    *,
    records: list[dict[str, Any]],
    artifact_storage_factory: Callable[[], Any],
) -> tuple[TrialArtifactSnapshot, ...]:
    artifact_ids, storage_paths = _trial_artifact_references(records)
    rows: dict[int, Artifact] = {}
    for artifact_id in sorted(artifact_ids):
        row = (
            db.query(Artifact)
            .filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            raise SiteAiAssertionError(
                "trial result references a missing artifact",
                failure_kind="record_assert_fail",
                evidence={"artifact_id": artifact_id},
            )
        rows[int(row.id)] = row
    for storage_path in sorted(storage_paths):
        try:
            location = parse_packfile_storage_key(storage_path)
        except ValueError as exc:
            raise SiteAiAssertionError(
                "trial result contains an invalid artifact storage path",
                failure_kind="record_assert_fail",
            ) from exc
        row = (
            db.query(Artifact)
            .filter(
                Artifact.file_id == location.file_id,
                Artifact.offset == location.offset,
                Artifact.size_bytes == location.size_bytes,
                Artifact.is_deleted.is_(False),
            )
            .one_or_none()
        )
        if row is None:
            raise SiteAiAssertionError(
                "trial result references a missing artifact storage path",
                failure_kind="record_assert_fail",
                evidence={"storage_path": storage_path},
            )
        rows[int(row.id)] = row

    if not rows:
        return ()
    storage = artifact_storage_factory()
    snapshots: list[TrialArtifactSnapshot] = []
    for artifact_id in sorted(rows):
        row = rows[artifact_id]
        storage_path = row.storage_path
        try:
            data = storage.get_bytes(storage_path)
        except Exception as exc:
            raise SiteAiAssertionError(
                "trial artifact bytes are unavailable",
                failure_kind="record_assert_fail",
                evidence={"artifact_id": artifact_id},
            ) from exc
        content_hash = xxhash.xxh3_128_hexdigest(data)
        if len(data) != int(row.size_bytes) or content_hash != str(row.content_hash):
            raise SiteAiAssertionError(
                "trial artifact bytes failed integrity validation",
                failure_kind="record_assert_fail",
                evidence={"artifact_id": artifact_id},
            )
        snapshots.append(
            TrialArtifactSnapshot(
                artifact_id=artifact_id,
                storage_path=storage_path,
                size_bytes=int(row.size_bytes),
                content_hash=str(row.content_hash),
                data=data,
            )
        )
    return tuple(snapshots)


def _trial_artifact_references(
    records: list[dict[str, Any]],
) -> tuple[set[int], set[str]]:
    """Read only the record contract's ``artifact_refs`` namespace.

    Extracted content is user data: a body may literally contain an
    ``artifact-pack://`` string and a domain may define a field named
    ``artifact_id``.  Neither is a platform artifact reference unless it is
    nested under ``artifact_refs``.
    """
    artifact_ids: set[int] = set()
    storage_paths: set[str] = set()

    def collect(ref: object) -> None:
        if _is_positive_int(ref):
            artifact_ids.add(int(ref))
            return
        if isinstance(ref, str) and ref.startswith("artifact-pack://"):
            storage_paths.add(ref)
            return
        if not isinstance(ref, dict):
            return
        for raw_key, item in ref.items():
            key = str(raw_key)
            if key in _ARTIFACT_ID_KEYS and _is_positive_int(item):
                artifact_ids.add(int(item))
            elif (
                key in _ARTIFACT_STORAGE_KEYS
                and isinstance(item, str)
                and item.startswith("artifact-pack://")
            ):
                storage_paths.add(item)

    for record in records:
        refs = record.get("artifact_refs")
        if isinstance(refs, dict):
            for ref in refs.values():
                collect(ref)
        elif isinstance(refs, (list, tuple)):
            for ref in refs:
                collect(ref)
    return artifact_ids, storage_paths


def _promote_trial_artifacts_to_public(
    db: Session,
    *,
    snapshots: tuple[TrialArtifactSnapshot, ...],
    records: list[dict[str, Any]],
    payload: dict[str, object],
) -> tuple[list[dict[str, Any]], dict[str, object]]:
    if current_trial_schema() is not None:
        raise RuntimeError("trial artifacts can only be promoted after leaving the trial context")
    artifact_ids: dict[int, int] = {}
    storage_paths: dict[str, str] = {}
    for snapshot in snapshots:
        public_artifact = store_artifact(db, snapshot.data, None)
        artifact_ids[snapshot.artifact_id] = int(public_artifact.id)
        storage_paths[snapshot.storage_path] = public_artifact.storage_path
    if snapshots:
        db.flush()
    public_records = [
        _rewrite_record_artifact_refs(
            record,
            artifact_ids=artifact_ids,
            storage_paths=storage_paths,
        )
        for record in records
    ]
    public_payload = dict(payload)
    for key in _TRIAL_LOCAL_ID_KEYS:
        public_payload.pop(key, None)
    for key in _ARTIFACT_ID_KEYS:
        value = public_payload.get(key)
        if _is_positive_int(value) and int(value) in artifact_ids:
            public_payload[key] = artifact_ids[int(value)]
        else:
            public_payload.pop(key, None)
    if isinstance(payload.get("record_view"), dict) and public_records:
        public_payload["record_view"] = public_records[0]
    if isinstance(payload.get("saved_records"), list):
        public_payload["saved_records"] = public_records
    return public_records, public_payload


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
    if not isinstance(ref, dict):
        return ref
    rewritten = dict(ref)
    for raw_key, value in ref.items():
        key = str(raw_key)
        if key in _ARTIFACT_ID_KEYS and _is_positive_int(value):
            artifact_id = int(value)
            if artifact_id not in artifact_ids:
                raise SiteAiAssertionError(
                    "trial artifact id was not promoted",
                    failure_kind="record_assert_fail",
                    evidence={"artifact_id": artifact_id},
                )
            rewritten[raw_key] = artifact_ids[artifact_id]
        elif (
            key in _ARTIFACT_STORAGE_KEYS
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
    return rewritten


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _public_persistence_savepoint(db: Any):
    begin_nested = getattr(db, "begin_nested", None)
    return begin_nested() if callable(begin_nested) else nullcontext()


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
) -> None:
    if not persist:
        return
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=records,
        stage=stage,
        staging_run_id=staging_run_id if stage == STAGING_STAGE else "",
        script_id=script_id,
    )
    render = render_site_package_url(package.package_path, url, db=db, stage=stage)
    for record in records:
        assert_render_contains_record(render, record, contract)


def site_ai_public_result(
    payload: dict[str, object],
    *,
    record_count: int,
    package: SiteAiPackage,
    stage: str,
) -> dict[str, object]:
    public = {key: value for key, value in payload.items() if not str(key).startswith("_site_ai_")}
    public["site_ai"] = {
        "package_id": package.id,
        "stage": stage,
        "status": package.status,
        "record_view_count": record_count,
        "staging_run_id": package.staging_run_id if stage == STAGING_STAGE else None,
    }
    return public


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
