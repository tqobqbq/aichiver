"""Host-only semantic helpers for disposable Site-AI acceptance.

This module is physically excluded from model reference snapshots.  Candidate
return values and remote responses are adversarial data: the public, site-
neutral trial-locator contract may identify rows, but only host-owned readback
and these parsers may establish their meaning.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from io import BytesIO
import hashlib
import json
import os
import re
from threading import Lock, Thread, current_thread
import unicodedata
from urllib.parse import unquote, urlsplit
from uuid import UUID
import warnings
from zipfile import BadZipFile, ZipFile

from PIL import Image, UnidentifiedImageError

from webarchiver.artifact_identity import artifact_content_key, artifact_size_bytes
from webarchiver.http_content_type import normalize_persisted_content_type_identity
from webarchiver.site_ai.db_broker import (
    BackendEndProof,
    BrokerSettlementProof,
    PlatformResult,
    TransactionState,
)
from webarchiver.site_ai.db_broker_transaction import (
    BrokeredTransaction,
    BrokerPhase,
)
from webarchiver.site_ai.disposable_acceptance import AcceptanceObservation
from webarchiver.site_ai.helper_rpc import (
    HelperBackendEffect,
    HelperEffectLedgerEvidence,
    HelperEffectRecord,
)
from webarchiver.site_ai.host_validation_qualification import (
    QualificationPlanProbeEvidence,
)
from webarchiver.site_ai.production_trial_readback import (
    ProductionTrialReadbackProof,
    ReadbackItemFact,
    consume_production_trial_readback_proof,
    readback_value_sha256,
)
from webarchiver.site_ai.trial_evidence_manifest import (
    FieldLocator,
    TrialEvidenceManifest,
    TrialEvidenceManifestError,
    TrialEvidenceItem,
    parse_trial_evidence_manifest,
)
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.url_identity import canonical_wire_url

_DIGIT_ID_RE = re.compile(r"[1-9][0-9]{0,19}\Z")
_UGOIRA_FRAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}\Z")
_MAX_JSON_BYTES = 8 * 1024 * 1024
_MAX_LISTING_WORKS = 2_000
_MAX_EMBEDDED_IMAGES = 512
_MAX_UGOIRA_FRAMES = 10_000
_MAX_IMAGE_PIXELS = 40_000_000
_MAX_ARCHIVE_OBSERVATIONS = 512
_MAX_UGOIRA_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
_MAX_UGOIRA_FRAME_BYTES = 32 * 1024 * 1024
_PIXIV_MEDIA_HOSTS = frozenset({"i.pximg.net", "s.pximg.net"})
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_BUSINESS_PROFILE = "webarchiver-site-ai-pixiv-business-v1"
_ARTIFACT_ISSUER = object()
_BUSINESS_ISSUER = object()
_AUTHORITY_LOCK = Lock()
_LIVE_ARTIFACT_READBACKS: dict[
    "ProductionArtifactReadback", "_ArtifactAuthorityState"
] = {}
_LIVE_BUSINESS_PROOFS: dict[
    "ProductionPixivBusinessProof", "_BusinessAuthorityState"
] = {}

_STANDARD_PERSISTENCE_TABLES = frozenset(
    {
        "artifact_files",
        "artifacts",
        "crawl_plans",
        "get_captures",
        "get_urls",
        "post_captures",
        "post_urls",
    }
)


class ProductionOracleError(RuntimeError):
    """Host semantic evidence is absent, malformed, or contradictory."""


@dataclass(frozen=True, slots=True)
class PixivListingWork:
    work_id: str
    owner_id: str
    kind: str
    illust_type: int | None
    page_count: int | None


@dataclass(frozen=True, slots=True)
class PixivNovelDetail:
    work_id: str
    owner_id: str
    title: str
    content: str
    cover_url: str | None
    embedded_images: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class PixivIllustDetail:
    work_id: str
    owner_id: str
    illust_type: int
    page_count: int
    title: str
    description: str


@dataclass(frozen=True, slots=True)
class PixivMediaPage:
    original_url: str
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class PixivUgoiraFrame:
    file_name: str
    delay_ms: int


@dataclass(frozen=True, slots=True)
class PixivUgoiraMetadata:
    original_url: str
    preview_url: str | None
    frame_mime_type: str
    frames: tuple[PixivUgoiraFrame, ...]


@dataclass(frozen=True, slots=True)
class ImageProof:
    content_type: str
    image_format: str
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class UgoiraZipProof:
    content_type: str
    frame_count: int
    uncompressed_bytes: int


@dataclass(frozen=True, slots=True, eq=False)
class ProductionArtifactReadback:
    """One exact archive helper effect independently read from DB and packfile."""

    transaction: BrokeredTransaction = field(repr=False)
    settlement: BrokerSettlementProof = field(repr=False)
    ledger: HelperEffectLedgerEvidence = field(repr=False)
    call_index: int
    artifact_id: int
    content_key: str
    file_id: int
    offset: int
    size_bytes: int
    file_written_bytes: int
    artifact_deleted: bool
    artifact_created_at: datetime
    capture_kind: str
    capture_id: int
    capture_artifact_id: int
    request_artifact_id: int | None
    response_artifact_id: int | None
    url_id: int
    requested_url: str
    capture_started_at: datetime
    capture_finished_at: datetime
    http_status: int | None
    content_type: str
    capture_deleted: bool
    final_url_override: str | None
    url_deleted: bool
    payload: bytes = field(repr=False)
    payload_sha256: str
    snapshot_sha256: str
    owner_pid: int
    owner_thread: Thread = field(repr=False)
    _issuer: object = field(repr=False)

    def __post_init__(self) -> None:
        if not _artifact_readback_facts_valid(self):
            raise ValueError("production artifact readback is unavailable")

    def __reduce__(self) -> object:
        raise ProductionOracleError("production artifact readback is unavailable")


@dataclass(frozen=True, slots=True, eq=False)
class ProductionPixivBusinessProof:
    """One owner-bound semantic verdict; only the consume API may project it."""

    qualification: QualificationPlanProbeEvidence = field(repr=False)
    readback: ProductionTrialReadbackProof = field(repr=False)
    candidate_digest: str
    apex_domain_id: int
    subject_sha256: str
    evidence_sha256: str
    readback_sha256: str
    target_count: int
    new_table_count: int
    saved_row_count: int
    artifact_count: int
    capture_count: int
    crawl_plan_count: int
    snapshot_sha256: str
    owner_pid: int
    owner_thread: Thread = field(repr=False)
    _issuer: object = field(repr=False)

    def __post_init__(self) -> None:
        if not _business_proof_facts_valid(self):
            raise ValueError("production Pixiv business proof is unavailable")

    def __reduce__(self) -> object:
        raise ProductionOracleError("production Pixiv business proof is unavailable")


@dataclass(frozen=True, slots=True)
class _ArtifactAuthorityState:
    observation: ProductionArtifactReadback
    transaction: BrokeredTransaction
    settlement: BrokerSettlementProof
    ledger: HelperEffectLedgerEvidence
    group: object
    ordinal: int
    count: int
    snapshot_sha256: str
    owner_pid: int
    owner_thread: Thread


@dataclass(frozen=True, slots=True)
class _BusinessAuthorityState:
    proof: ProductionPixivBusinessProof
    qualification: QualificationPlanProbeEvidence
    readback: ProductionTrialReadbackProof
    snapshot_sha256: str
    owner_pid: int
    owner_thread: Thread


@dataclass(frozen=True, slots=True)
class _SelectedWorkEvidence:
    entry: int
    work_id: str
    owner_id: str
    kind: str
    plan_id: int
    item_snapshot_sha256: str
    artifact_snapshots: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ExpectedMedia:
    url: str
    dimensions: tuple[int, int] | None
    ugoira: PixivUgoiraMetadata | None = None


class _NextDataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._active = False
        self._seen = 0
        self._chunks: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag.casefold() != "script":
            return
        attributes = {name.casefold(): value for name, value in attrs}
        if attributes.get("id") == "__NEXT_DATA__":
            self._seen += 1
            self._active = True

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "script" and self._active:
            self._active = False

    def handle_data(self, data: str) -> None:
        if self._active:
            self._chunks.append(data)

    def result(self) -> str:
        if self._seen != 1 or self._active or not self._chunks:
            raise ProductionOracleError("Pixiv listing payload is unavailable")
        return "".join(self._chunks)


def prove_production_artifact_readbacks(
    transaction: BrokeredTransaction,
    ledger: HelperEffectLedgerEvidence,
) -> tuple[ProductionArtifactReadback, ...]:
    """Read every successful ``archive_capture`` before the root rollback."""

    if type(transaction) is not BrokeredTransaction:
        raise TypeError("production artifact readback requires BrokeredTransaction")
    if type(ledger) is not HelperEffectLedgerEvidence:
        raise TypeError("production artifact readback requires helper ledger")
    try:
        settlement = transaction.assert_settled()
    except Exception:
        raise ProductionOracleError(
            "production artifact transaction is not settled"
        ) from None
    broker = ledger.broker
    backend = getattr(broker, "backend", None)
    store = getattr(backend, "store", None)
    if (
        type(settlement) is not BrokerSettlementProof
        or transaction.phase is not BrokerPhase.SETTLED
        or transaction.settlement_proof is not settlement
        or not settlement.committable
        or ledger.owner_pid != os.getpid()
        or ledger.owner_thread is not current_thread()
        or getattr(store, "_transaction", None) is not transaction
        or broker.settlement_proof is None
        or not broker.settlement_proof.committable
    ):
        raise ProductionOracleError(
            "production artifact transaction identity is unavailable"
        )
    records = tuple(
        record
        for record in ledger.records
        if record.method == "archive_capture" and record.result == "ok"
    )
    if len(records) > _MAX_ARCHIVE_OBSERVATIONS:
        raise ProductionOracleError("production artifact readback exceeds its bound")
    storage = build_artifact_storage()
    observations: list[ProductionArtifactReadback] = []
    group = object()
    try:
        for record in records:
            observations.append(
                _read_production_artifact(
                    transaction,
                    settlement=settlement,
                    ledger=ledger,
                    record=record,
                    storage=storage,
                )
            )
        result = tuple(observations)
        with _AUTHORITY_LOCK:
            for ordinal, observation in enumerate(result):
                _LIVE_ARTIFACT_READBACKS[observation] = _ArtifactAuthorityState(
                    observation=observation,
                    transaction=transaction,
                    settlement=settlement,
                    ledger=ledger,
                    group=group,
                    ordinal=ordinal,
                    count=len(result),
                    snapshot_sha256=observation.snapshot_sha256,
                    owner_pid=os.getpid(),
                    owner_thread=current_thread(),
                )
        return result
    except BaseException:
        revoke_production_artifact_readbacks(tuple(observations))
        raise


def revoke_production_artifact_readbacks(value: object) -> None:
    """Idempotently erase artifact-readback authority on a terminal path."""

    if type(value) is ProductionArtifactReadback:
        values = (value,)
    elif type(value) is tuple:
        values = value
    else:
        return
    with _AUTHORITY_LOCK:
        for observation in values:
            if type(observation) is ProductionArtifactReadback:
                _LIVE_ARTIFACT_READBACKS.pop(observation, None)


def evaluate_production_pixiv_business(
    *,
    qualification: QualificationPlanProbeEvidence,
    readback: ProductionTrialReadbackProof,
    artifacts: tuple[ProductionArtifactReadback, ...],
    subject: str,
) -> ProductionPixivBusinessProof:
    """Consume exact rollback evidence and mint one canonical Pixiv verdict."""

    normalized_subject = _normalized_text(subject) if type(subject) is str else ""
    _validate_business_inputs(
        qualification=qualification,
        readback=readback,
        artifacts=artifacts,
        subject=normalized_subject,
    )
    try:
        consume_production_trial_readback_proof(
            readback,
            transaction=qualification.transaction,
            settlement=readback.settlement,
            manifest=qualification.trial_result,
        )
        _consume_production_artifact_readbacks(
            artifacts,
            transaction=qualification.transaction,
            settlement=readback.settlement,
            ledger=qualification.helper_effect_ledger,
        )
        selected = _evaluate_pixiv_business_facts(
            qualification=qualification,
            readback=readback,
            artifacts=artifacts,
            subject=normalized_subject,
        )
    except ProductionOracleError:
        raise
    except Exception as exc:
        raise ProductionOracleError("production Pixiv business proof failed") from exc

    plan_ids = {item.plan_id for item in selected}
    row_identities = {
        (locator.table, locator.key)
        for item in qualification.trial_result.items
        for _alias, locator in item.rows
    }
    table_names = {
        locator.table
        for item in qualification.trial_result.items
        for _alias, locator in item.rows
    }
    evidence_sha256 = _json_sha256(
        {
            "profile": _BUSINESS_PROFILE,
            "candidate": qualification.candidate_digest,
            "apex_domain_id": qualification.apex_domain_id,
            "subject_sha256": _text_sha256(normalized_subject),
            "entry_urls": list(qualification.entry_urls),
            "readback_sha256": readback.snapshot_sha256,
            "ledger": [
                qualification.helper_effect_ledger.broker_id,
                qualification.helper_effect_ledger.backend_id,
            ],
            "works": [
                {
                    "entry": item.entry,
                    "work_id_sha256": _text_sha256(item.work_id),
                    "owner_id_sha256": _text_sha256(item.owner_id),
                    "kind": item.kind,
                    "plan_id": item.plan_id,
                    "item_sha256": item.item_snapshot_sha256,
                    "artifact_sha256": list(item.artifact_snapshots),
                }
                for item in selected
            ],
        }
    )
    values = {
        "candidate_digest": qualification.candidate_digest,
        "apex_domain_id": qualification.apex_domain_id,
        "subject_sha256": _text_sha256(normalized_subject),
        "evidence_sha256": evidence_sha256,
        "readback_sha256": readback.snapshot_sha256,
        "target_count": len(qualification.entry_urls),
        "new_table_count": len(table_names - _STANDARD_PERSISTENCE_TABLES),
        "saved_row_count": len(row_identities),
        "artifact_count": len({artifact.artifact_id for artifact in artifacts}),
        "capture_count": len(artifacts),
        "crawl_plan_count": len(plan_ids),
    }
    snapshot_sha256 = _business_snapshot_sha256(values)
    proof = ProductionPixivBusinessProof(
        qualification=qualification,
        readback=readback,
        snapshot_sha256=snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        _issuer=_BUSINESS_ISSUER,
        **values,
    )
    state = _BusinessAuthorityState(
        proof=proof,
        qualification=qualification,
        readback=readback,
        snapshot_sha256=snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
    )
    with _AUTHORITY_LOCK:
        _LIVE_BUSINESS_PROOFS[proof] = state
    return proof


def consume_production_pixiv_business_proof(
    proof: ProductionPixivBusinessProof,
    *,
    qualification: QualificationPlanProbeEvidence,
    readback: ProductionTrialReadbackProof,
) -> AcceptanceObservation:
    """One-shot, value-free projection of an exact child-local verdict."""

    if type(proof) is not ProductionPixivBusinessProof:
        raise ProductionOracleError("production Pixiv business proof is unavailable")
    with _AUTHORITY_LOCK:
        state = _LIVE_BUSINESS_PROOFS.get(proof)
        valid = bool(
            state is not None
            and state.proof is proof
            and state.qualification is qualification
            and state.readback is readback
            and proof.qualification is qualification
            and proof.readback is readback
            and state.snapshot_sha256 == proof.snapshot_sha256
            and state.owner_pid == os.getpid()
            and state.owner_thread is current_thread()
            and proof.owner_pid == state.owner_pid
            and proof.owner_thread is state.owner_thread
            and _business_proof_facts_valid(proof)
            and _rolled_back_identity_is_valid(qualification, readback)
        )
        if valid:
            _LIVE_BUSINESS_PROOFS.pop(proof, None)
    if not valid:
        raise ProductionOracleError("production Pixiv business proof is unavailable")
    return AcceptanceObservation(
        production_runtime=True,
        targets_exercised=proof.target_count,
        qualification_plan_probe_attempts=sum(qualification.attempts_by_url),
        successful_qualification_plan_probe_attempts=sum(
            qualification.successes_by_url
        ),
        durable_content=True,
        fetch_time=True,
        invocations=1,
        budget_exhausted=False,
        budget_exhausted_reason=None,
        new_table_count=proof.new_table_count,
        saved_row_count=proof.saved_row_count,
        artifact_count=proof.artifact_count,
        capture_count=proof.capture_count,
        crawl_plan_count=proof.crawl_plan_count,
    )


def revoke_production_pixiv_business_proof(value: object) -> None:
    """Idempotently erase an unprojected business authority."""

    if type(value) is not ProductionPixivBusinessProof:
        return
    with _AUTHORITY_LOCK:
        _LIVE_BUSINESS_PROOFS.pop(value, None)


def parse_pixiv_listing(
    payload: bytes,
    *,
    kind: str,
    subject: str,
) -> tuple[PixivListingWork, ...]:
    """Independently parse one first-page Pixiv tag listing response."""

    shape = {
        "novel": ("Novel", "novel"),
        "manga": ("Manga", "manga"),
        "illustration": ("IllustAndUgoira", "illust"),
    }.get(kind)
    normalized_subject = _normalized_text(subject) if type(subject) is str else ""
    if shape is None or not normalized_subject:
        raise ValueError("Pixiv listing oracle inputs are invalid")
    carrier, category = shape
    parser = _NextDataParser()
    try:
        parser.feed(_utf8(payload, label="Pixiv listing"))
        parser.close()
        document = _strict_json_text(parser.result(), label="Pixiv listing")
        props = _mapping(document, "props")
        page_props = _mapping(props, "pageProps")
        dehydrated = _mapping(page_props, "dehydratedState")
        queries = dehydrated.get("queries")
        if type(queries) is not list or len(queries) > 64:
            raise ProductionOracleError("Pixiv listing query state is invalid")
        matches: list[dict[str, object]] = []
        for query in queries:
            if type(query) is not dict:
                continue
            if _work_query_matches(
                query.get("queryKey"),
                carrier=carrier,
                subject=normalized_subject,
                kind=kind,
            ):
                matches.append(query)
        if len(matches) != 1:
            raise ProductionOracleError("Pixiv listing work query is ambiguous")
        state = _mapping(matches[0], "state")
        data = _mapping(state, "data")
        collection = _mapping(data, category)
        raw_works = collection.get("data")
        if type(raw_works) is not list or not 1 <= len(raw_works) <= _MAX_LISTING_WORKS:
            raise ProductionOracleError("Pixiv listing work set is invalid")
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, ProductionOracleError):
            raise
        raise ProductionOracleError("Pixiv listing payload is malformed") from exc

    works: list[PixivListingWork] = []
    seen: set[str] = set()
    for raw_work in raw_works:
        if type(raw_work) is not dict:
            continue
        work_id = _source_id(raw_work.get("id"))
        owner_id = _source_id(raw_work.get("userId"))
        tags = raw_work.get("tags")
        if (
            work_id is None
            or owner_id is None
            or type(tags) is not list
            or not any(
                type(tag) is str and _normalized_text(tag) == normalized_subject
                for tag in tags
            )
            or work_id in seen
        ):
            continue
        illust_type = raw_work.get("illustType")
        page_count = _optional_positive_int(raw_work.get("pageCount"))
        work_kind = kind
        if kind == "novel":
            illust_type = None
        elif kind == "manga":
            if illust_type != 1 or page_count is None:
                continue
        elif illust_type == 0 and page_count is not None:
            work_kind = "illustration"
        elif illust_type == 2 and page_count is not None:
            work_kind = "ugoira"
        else:
            continue
        seen.add(work_id)
        works.append(
            PixivListingWork(
                work_id=work_id,
                owner_id=owner_id,
                kind=work_kind,
                illust_type=illust_type if type(illust_type) is int else None,
                page_count=page_count,
            )
        )
    if not works:
        raise ProductionOracleError("Pixiv listing has no qualified work")
    return tuple(works)


def parse_pixiv_novel_detail(
    payload: bytes,
    *,
    work_id: str,
    owner_id: str,
    subject: str,
) -> PixivNovelDetail:
    document = _pixiv_ajax_body(payload, label="Pixiv novel detail")
    if (
        _source_id(document.get("id")) != work_id
        or _source_id(document.get("userId")) != owner_id
        or not _pixiv_tags_contain(document.get("tags"), subject, owner_id)
    ):
        raise ProductionOracleError("Pixiv novel detail identity is invalid")
    title = document.get("title")
    content = document.get("content")
    if (
        type(title) is not str
        or not _normalized_text(title)
        or type(content) is not str
        or not _normalized_text(content)
    ):
        raise ProductionOracleError("Pixiv novel primary content is empty")
    cover_url = _optional_pixiv_media_url(
        document.get("coverUrl"),
        label="Pixiv novel cover",
    )
    embedded_images = _pixiv_embedded_images(document.get("textEmbeddedImages"))
    return PixivNovelDetail(
        work_id=work_id,
        owner_id=owner_id,
        title=title,
        content=content,
        cover_url=cover_url,
        embedded_images=embedded_images,
    )


def parse_pixiv_illust_detail(
    payload: bytes,
    *,
    work_id: str,
    owner_id: str,
    expected_illust_type: int,
    subject: str,
) -> PixivIllustDetail:
    if expected_illust_type not in {0, 1, 2}:
        raise ValueError("Pixiv illustration type is invalid")
    document = _pixiv_ajax_body(payload, label="Pixiv illustration detail")
    page_count = _optional_positive_int(document.get("pageCount"))
    title = document.get("title")
    description = document.get("description")
    if (
        _source_id(document.get("id")) != work_id
        or _source_id(document.get("illustId")) != work_id
        or _source_id(document.get("userId")) != owner_id
        or document.get("illustType") != expected_illust_type
        or page_count is None
        or not _pixiv_tags_contain(document.get("tags"), subject, owner_id)
        or type(title) is not str
        or not _normalized_text(title)
        or type(description) is not str
    ):
        raise ProductionOracleError("Pixiv illustration detail identity is invalid")
    return PixivIllustDetail(
        work_id=work_id,
        owner_id=owner_id,
        illust_type=expected_illust_type,
        page_count=page_count,
        title=title,
        description=description,
    )


def parse_pixiv_media_pages(
    payload: bytes,
    *,
    expected_count: int,
    work_id: str | None = None,
) -> tuple[PixivMediaPage, ...]:
    if type(expected_count) is not int or not 1 <= expected_count <= 10_000:
        raise ValueError("Pixiv media page count is invalid")
    if work_id is not None and _source_id(work_id) != work_id:
        raise ValueError("Pixiv media work identity is invalid")
    body = _pixiv_ajax_value(payload, label="Pixiv media pages")
    if type(body) is not list or len(body) != expected_count:
        raise ProductionOracleError("Pixiv media inventory cardinality is invalid")
    pages: list[PixivMediaPage] = []
    seen: set[str] = set()
    for index, raw_page in enumerate(body):
        if type(raw_page) is not dict:
            raise ProductionOracleError("Pixiv media page is invalid")
        urls = raw_page.get("urls")
        width = raw_page.get("width")
        height = raw_page.get("height")
        original = urls.get("original") if type(urls) is dict else None
        canonical = _pixiv_media_url(original, label="Pixiv media page")
        parts = urlsplit(canonical)
        expected_name = f"{work_id}_p{index}." if work_id is not None else None
        if (
            parts.hostname != "i.pximg.net"
            or type(width) is not int
            or type(height) is not int
            or not 1 <= width <= 100_000
            or not 1 <= height <= 100_000
            or canonical in seen
            or (
                expected_name is not None
                and expected_name not in parts.path.rsplit("/", 1)[-1]
            )
        ):
            raise ProductionOracleError("Pixiv media page is invalid")
        seen.add(canonical)
        pages.append(PixivMediaPage(canonical, width, height))
    return tuple(pages)


def parse_pixiv_ugoira_metadata(
    payload: bytes,
    *,
    work_id: str,
) -> PixivUgoiraMetadata:
    """Validate the animation inventory selected for one ugoira work."""

    if _source_id(work_id) != work_id:
        raise ValueError("Pixiv ugoira work identity is invalid")
    body = _pixiv_ajax_body(payload, label="Pixiv ugoira metadata")
    original_url = _pixiv_media_url(
        body.get("originalSrc"),
        label="Pixiv ugoira original",
    )
    original_parts = urlsplit(original_url)
    if (
        original_parts.hostname != "i.pximg.net"
        or not original_parts.path.casefold().endswith(".zip")
        or f"/{work_id}_ugoira" not in original_parts.path
    ):
        raise ProductionOracleError("Pixiv ugoira original is invalid")
    raw_preview = body.get("src")
    preview_url = (
        None
        if raw_preview is None
        else _pixiv_media_url(raw_preview, label="Pixiv ugoira preview")
    )
    frame_mime_type = body.get("mime_type")
    raw_frames = body.get("frames")
    if (
        frame_mime_type not in {"image/jpeg", "image/png"}
        or type(raw_frames) is not list
        or not 1 <= len(raw_frames) <= _MAX_UGOIRA_FRAMES
    ):
        raise ProductionOracleError("Pixiv ugoira frame inventory is invalid")
    frames: list[PixivUgoiraFrame] = []
    seen: set[str] = set()
    for raw_frame in raw_frames:
        if type(raw_frame) is not dict or set(raw_frame) != {"file", "delay"}:
            raise ProductionOracleError("Pixiv ugoira frame is invalid")
        file_name = raw_frame.get("file")
        delay = raw_frame.get("delay")
        if (
            type(file_name) is not str
            or _UGOIRA_FRAME_RE.fullmatch(file_name) is None
            or file_name in seen
            or type(delay) is not int
            or not 1 <= delay <= 60_000
        ):
            raise ProductionOracleError("Pixiv ugoira frame is invalid")
        seen.add(file_name)
        frames.append(PixivUgoiraFrame(file_name, delay))
    return PixivUgoiraMetadata(
        original_url=original_url,
        preview_url=preview_url,
        frame_mime_type=frame_mime_type,
        frames=tuple(frames),
    )


def inspect_ugoira_zip_payload(
    payload: bytes,
    *,
    content_type: str,
    metadata: PixivUgoiraMetadata,
) -> UgoiraZipProof:
    """Require one complete ZIP whose exact decoded frames match metadata."""

    media_type = (
        content_type.partition(";")[0].strip().casefold()
        if type(content_type) is str
        else ""
    )
    if (
        type(payload) is not bytes
        or not payload
        or media_type not in {"application/zip", "application/octet-stream"}
        or type(metadata) is not PixivUgoiraMetadata
    ):
        raise ProductionOracleError("Pixiv ugoira ZIP is invalid")
    expected_names = tuple(frame.file_name for frame in metadata.frames)
    total = 0
    try:
        with ZipFile(BytesIO(payload), mode="r") as archive:
            infos = tuple(archive.infolist())
            if tuple(info.filename for info in infos) != expected_names or len(
                infos
            ) != len(expected_names):
                raise ProductionOracleError(
                    "Pixiv ugoira ZIP frame inventory is invalid"
                )
            for info in infos:
                if (
                    info.is_dir()
                    or info.flag_bits & 0x1
                    or info.file_size <= 0
                    or info.file_size > _MAX_UGOIRA_FRAME_BYTES
                    or info.compress_size < 0
                ):
                    raise ProductionOracleError("Pixiv ugoira ZIP frame is invalid")
                total += info.file_size
                if total > _MAX_UGOIRA_UNCOMPRESSED_BYTES:
                    raise ProductionOracleError(
                        "Pixiv ugoira ZIP exceeds its decoded bound"
                    )
                frame_payload = archive.read(info)
                if len(frame_payload) != info.file_size:
                    raise ProductionOracleError("Pixiv ugoira ZIP frame is truncated")
                inspect_image_payload(
                    frame_payload,
                    content_type=metadata.frame_mime_type,
                )
    except ProductionOracleError:
        raise
    except (BadZipFile, KeyError, OSError, RuntimeError, ValueError) as exc:
        raise ProductionOracleError("Pixiv ugoira ZIP decoding failed") from exc
    return UgoiraZipProof(
        content_type=media_type,
        frame_count=len(expected_names),
        uncompressed_bytes=total,
    )


def inspect_image_payload(
    payload: bytes,
    *,
    content_type: str,
    expected_dimensions: tuple[int, int] | None = None,
) -> ImageProof:
    """Require MIME/magic agreement plus a complete bounded Pillow decode."""

    if type(payload) is not bytes or not payload:
        raise ProductionOracleError("representative image bytes are empty")
    if type(content_type) is not str:
        raise ProductionOracleError("representative image MIME is invalid")
    if expected_dimensions is not None and (
        type(expected_dimensions) is not tuple
        or len(expected_dimensions) != 2
        or any(type(value) is not int or value <= 0 for value in expected_dimensions)
    ):
        raise ValueError("representative image dimensions are invalid")
    media_type = content_type.partition(";")[0].strip().casefold()
    expected_formats = {
        "image/jpeg": {"JPEG"},
        "image/png": {"PNG"},
        "image/gif": {"GIF"},
        "image/webp": {"WEBP"},
    }.get(media_type)
    if expected_formats is None:
        raise ProductionOracleError("representative image MIME is unsupported")
    if not _complete_image_container(payload, media_type=media_type):
        raise ProductionOracleError("representative image container is incomplete")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(payload)) as image:
                image_format = str(image.format or "").upper()
                width, height = image.size
                if (
                    image_format not in expected_formats
                    or type(width) is not int
                    or type(height) is not int
                    or width <= 0
                    or height <= 0
                    or width * height > _MAX_IMAGE_PIXELS
                    or (
                        expected_dimensions is not None
                        and (width, height) != expected_dimensions
                    )
                ):
                    raise ProductionOracleError(
                        "representative image type or dimensions are invalid"
                    )
                image.verify()
            with Image.open(BytesIO(payload)) as decoded:
                decoded.load()
                if str(decoded.format or "").upper() != image_format:
                    raise ProductionOracleError(
                        "representative image decoding is inconsistent"
                    )
    except ProductionOracleError:
        raise
    except (
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
    ) as exc:
        raise ProductionOracleError("representative image decoding failed") from exc
    return ImageProof(media_type, image_format, width, height)


def pixiv_referer_is_valid(headers: tuple[tuple[str, str], ...]) -> bool:
    """Recognize one authored Pixiv Referer for a one-hop media request."""

    if type(headers) is not tuple or any(
        type(item) is not tuple
        or len(item) != 2
        or type(item[0]) is not str
        or type(item[1]) is not str
        for item in headers
    ):
        return False
    values = [value for name, value in headers if name.casefold() == "referer"]
    if len(values) != 1:
        return False
    try:
        canonical = canonical_wire_url(values[0])
        parts = urlsplit(canonical)
    except (TypeError, ValueError):
        return False
    return bool(
        parts.scheme == "https"
        and parts.hostname == "www.pixiv.net"
        and parts.username is None
        and parts.password is None
        and parts.port in {None, 443}
    )


def normalized_content_text(value: object) -> str | None:
    """Finite lossless normalization used only for oracle equality checks."""

    if type(value) is not str:
        return None
    return _normalized_text(value.replace("\r\n", "\n").replace("\r", "\n"))


def _read_production_artifact(
    transaction: BrokeredTransaction,
    *,
    settlement: BrokerSettlementProof,
    ledger: HelperEffectLedgerEvidence,
    record: HelperEffectRecord,
    storage: object,
) -> ProductionArtifactReadback:
    effect = record.effect
    if (
        type(record) is not HelperEffectRecord
        or type(effect) is not HelperBackendEffect
        or effect.method != "archive_capture"
        or effect.capture_kind not in {"get", "post"}
        or not _positive_identifier(effect.artifact_id)
        or not _positive_identifier(effect.capture_id)
        or not _positive_identifier(effect.url_id)
    ):
        raise ProductionOracleError("archive helper effect is unavailable")
    assert effect.artifact_id is not None
    assert effect.capture_id is not None
    assert effect.url_id is not None
    artifact_row = _control_exactly_one(
        transaction,
        "SELECT a.content_key::text AS content_key, a.file_id::bigint AS file_id, "
        "a.offset::bigint AS artifact_offset, a.is_deleted AS artifact_deleted, "
        "a.created_at AS artifact_created_at, "
        "f.written_bytes::bigint AS file_written_bytes "
        "FROM ONLY public.artifacts AS a "
        "JOIN ONLY public.artifact_files AS f ON f.id = a.file_id "
        "WHERE a.id = %s",
        (effect.artifact_id,),
        columns=(
            "content_key",
            "file_id",
            "artifact_offset",
            "artifact_deleted",
            "artifact_created_at",
            "file_written_bytes",
        ),
    )
    (
        content_key_text,
        file_id,
        offset,
        artifact_deleted,
        artifact_created_at,
        file_written_bytes,
    ) = artifact_row
    try:
        content_key = UUID(content_key_text)
        size_bytes = artifact_size_bytes(content_key)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ProductionOracleError("artifact content identity is invalid") from exc
    if (
        type(content_key_text) is not str
        or str(content_key) != content_key_text.casefold()
        or not _positive_identifier(file_id)
        or type(offset) is not int
        or offset < 0
        or type(file_written_bytes) is not int
        or file_written_bytes < offset + size_bytes
        or type(artifact_deleted) is not bool
        or not _aware_datetime(artifact_created_at)
    ):
        raise ProductionOracleError("artifact storage row is invalid")
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise ProductionOracleError("artifact packfile reader is unavailable")
    try:
        payload = get_bytes(f"artifact-pack://{file_id}/{offset}/{size_bytes}")
    except Exception as exc:
        raise ProductionOracleError("artifact packfile range is unavailable") from exc
    if (
        type(payload) is not bytes
        or len(payload) != size_bytes
        or artifact_content_key(payload) != content_key
    ):
        raise ProductionOracleError("artifact packfile identity differs")

    capture_table = "get_captures" if effect.capture_kind == "get" else "post_captures"
    artifact_column = (
        "artifact_id" if effect.capture_kind == "get" else "response_artifact_id"
    )
    capture_row = _control_exactly_one(
        transaction,
        "SELECT c.url_id::bigint AS url_id, "
        f"c.{artifact_column}::bigint AS capture_artifact_id, "
        + (
            "NULL::bigint AS request_artifact_id, "
            "NULL::bigint AS response_artifact_id, "
            if effect.capture_kind == "get"
            else "c.request_artifact_id::bigint AS request_artifact_id, "
            "c.response_artifact_id::bigint AS response_artifact_id, "
        )
        + "c.started_at AS capture_started_at, "
        "c.finished_at AS capture_finished_at, c.http_status AS http_status, "
        "ct.name::text AS content_type, c.is_deleted AS capture_deleted, "
        "c.final_url_override AS final_url_override "
        f"FROM ONLY public.{capture_table} AS c "
        "JOIN ONLY public.content_type_codes AS ct ON ct.id = c.content_type_code "
        "WHERE c.id = %s",
        (effect.capture_id,),
        columns=(
            "url_id",
            "capture_artifact_id",
            "request_artifact_id",
            "response_artifact_id",
            "capture_started_at",
            "capture_finished_at",
            "http_status",
            "content_type",
            "capture_deleted",
            "final_url_override",
        ),
    )
    (
        url_id,
        capture_artifact_id,
        request_artifact_id,
        response_artifact_id,
        capture_started_at,
        capture_finished_at,
        http_status,
        content_type,
        capture_deleted,
        final_url_override,
    ) = capture_row
    url_table = "get_urls" if effect.capture_kind == "get" else "post_urls"
    requested_url, url_deleted = _control_exactly_one(
        transaction,
        f"SELECT original_url, is_deleted FROM ONLY public.{url_table} WHERE id = %s",
        (effect.url_id,),
        columns=("original_url", "is_deleted"),
    )
    values: dict[str, object] = {
        "call_index": record.call_index,
        "artifact_id": effect.artifact_id,
        "content_key": str(content_key),
        "file_id": file_id,
        "offset": offset,
        "size_bytes": size_bytes,
        "file_written_bytes": file_written_bytes,
        "artifact_deleted": artifact_deleted,
        "artifact_created_at": artifact_created_at,
        "capture_kind": effect.capture_kind,
        "capture_id": effect.capture_id,
        "capture_artifact_id": capture_artifact_id,
        "request_artifact_id": request_artifact_id,
        "response_artifact_id": response_artifact_id,
        "url_id": url_id,
        "requested_url": requested_url,
        "capture_started_at": capture_started_at,
        "capture_finished_at": capture_finished_at,
        "http_status": http_status,
        "content_type": content_type,
        "capture_deleted": capture_deleted,
        "final_url_override": final_url_override,
        "url_deleted": url_deleted,
        "payload": payload,
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
    }
    snapshot_sha256 = _artifact_snapshot_sha256(values)
    return ProductionArtifactReadback(
        transaction=transaction,
        settlement=settlement,
        ledger=ledger,
        snapshot_sha256=snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        _issuer=_ARTIFACT_ISSUER,
        **values,
    )


def _artifact_readback_facts_valid(value: object) -> bool:
    if type(value) is not ProductionArtifactReadback:
        return False
    try:
        content_key = UUID(value.content_key)
        computed_key = artifact_content_key(value.payload)
        requested_url = canonical_wire_url(value.requested_url)
        snapshot = _artifact_snapshot_sha256(
            {
                name: getattr(value, name)
                for name in _ARTIFACT_SNAPSHOT_FIELDS
                if name != "snapshot_sha256"
            }
        )
    except (TypeError, ValueError, AttributeError):
        return False
    return bool(
        value._issuer is _ARTIFACT_ISSUER
        and type(value.transaction) is BrokeredTransaction
        and type(value.settlement) is BrokerSettlementProof
        and type(value.ledger) is HelperEffectLedgerEvidence
        and value.transaction.settlement_proof is value.settlement
        and _positive_identifier(value.call_index)
        and _positive_identifier(value.artifact_id)
        and str(content_key) == value.content_key
        and computed_key == content_key
        and _positive_identifier(value.file_id)
        and type(value.offset) is int
        and value.offset >= 0
        and type(value.size_bytes) is int
        and value.size_bytes == len(value.payload)
        and value.size_bytes == artifact_size_bytes(content_key)
        and type(value.file_written_bytes) is int
        and value.file_written_bytes >= value.offset + value.size_bytes
        and type(value.artifact_deleted) is bool
        and _aware_datetime(value.artifact_created_at)
        and value.capture_kind in {"get", "post"}
        and _positive_identifier(value.capture_id)
        and _positive_identifier(value.capture_artifact_id)
        and value.capture_artifact_id == value.artifact_id
        and (
            (
                value.capture_kind == "get"
                and value.request_artifact_id is None
                and value.response_artifact_id is None
            )
            or (
                value.capture_kind == "post"
                and _positive_identifier(value.request_artifact_id)
                and value.response_artifact_id == value.artifact_id
            )
        )
        and _positive_identifier(value.url_id)
        and requested_url == value.requested_url
        and _aware_datetime(value.capture_started_at)
        and _aware_datetime(value.capture_finished_at)
        and value.capture_started_at <= value.capture_finished_at
        and (
            value.http_status is None
            or type(value.http_status) is int
            and 100 <= value.http_status <= 599
        )
        and type(value.content_type) is str
        and bool(value.content_type)
        and type(value.capture_deleted) is bool
        and (
            value.final_url_override is None
            or type(value.final_url_override) is str
            and canonical_wire_url(value.final_url_override) == value.final_url_override
        )
        and type(value.url_deleted) is bool
        and type(value.payload) is bytes
        and value.payload_sha256 == hashlib.sha256(value.payload).hexdigest()
        and value.snapshot_sha256 == snapshot
        and value.owner_pid == os.getpid()
        and value.owner_thread is current_thread()
    )


_ARTIFACT_SNAPSHOT_FIELDS = (
    "call_index",
    "artifact_id",
    "content_key",
    "file_id",
    "offset",
    "size_bytes",
    "file_written_bytes",
    "artifact_deleted",
    "artifact_created_at",
    "capture_kind",
    "capture_id",
    "capture_artifact_id",
    "request_artifact_id",
    "response_artifact_id",
    "url_id",
    "requested_url",
    "capture_started_at",
    "capture_finished_at",
    "http_status",
    "content_type",
    "capture_deleted",
    "final_url_override",
    "url_deleted",
    "payload",
    "payload_sha256",
)


def _artifact_snapshot_sha256(values: dict[str, object]) -> str:
    return _json_sha256(
        {
            name: (
                hashlib.sha256(values[name]).hexdigest()
                if name == "payload" and type(values.get(name)) is bytes
                else (
                    values[name].isoformat()
                    if name
                    in {
                        "artifact_created_at",
                        "capture_started_at",
                        "capture_finished_at",
                    }
                    and type(values.get(name)) is datetime
                    else values.get(name)
                )
            )
            for name in _ARTIFACT_SNAPSHOT_FIELDS
        }
    )


def _control_exactly_one(
    transaction: BrokeredTransaction,
    statement: str,
    parameters: object,
    *,
    columns: tuple[str, ...],
) -> tuple[object, ...]:
    try:
        result = transaction.control_execute(statement, parameters, max_rows=2)
    except Exception:
        raise ProductionOracleError(
            "production artifact readback query failed"
        ) from None
    if (
        type(result) is not PlatformResult
        or result.columns != columns
        or type(result.rows) is not tuple
        or len(result.rows) != 1
        or type(result.rows[0]) is not tuple
        or len(result.rows[0]) != len(columns)
    ):
        raise ProductionOracleError("production artifact readback query is ambiguous")
    return result.rows[0]


def _validate_business_inputs(
    *,
    qualification: QualificationPlanProbeEvidence,
    readback: ProductionTrialReadbackProof,
    artifacts: tuple[ProductionArtifactReadback, ...],
    subject: str,
) -> None:
    if (
        type(qualification) is not QualificationPlanProbeEvidence
        or type(readback) is not ProductionTrialReadbackProof
        or type(artifacts) is not tuple
        or any(type(value) is not ProductionArtifactReadback for value in artifacts)
        or not subject
        or _normalized_text(subject) != subject
        or qualification.owner_pid != os.getpid()
        or qualification.owner_thread is not current_thread()
        or readback.owner_pid != qualification.owner_pid
        or readback.owner_thread is not qualification.owner_thread
        or readback.transaction is not qualification.transaction
        or readback.settlement is not qualification.transaction.settlement_proof
        or readback.manifest is not qualification.trial_result
        or qualification.helper_effect_ledger.owner_pid != qualification.owner_pid
        or qualification.helper_effect_ledger.owner_thread
        is not qualification.owner_thread
        or qualification.helper_effect_ledger.broker
        is not getattr(qualification.invocation, "_helper", None)
        or not _rolled_back_identity_is_valid(qualification, readback)
    ):
        raise ProductionOracleError("production business identity is unavailable")
    _validate_pixiv_entry_urls(qualification.entry_urls, subject=subject)


def _rolled_back_identity_is_valid(
    qualification: QualificationPlanProbeEvidence,
    readback: ProductionTrialReadbackProof,
) -> bool:
    if (
        type(qualification) is not QualificationPlanProbeEvidence
        or type(readback) is not ProductionTrialReadbackProof
    ):
        return False
    transaction = qualification.transaction
    backend_end = transaction.backend_end_proof
    return bool(
        type(transaction) is BrokeredTransaction
        and transaction.state is TransactionState.ROLLED_BACK
        and transaction.phase is BrokerPhase.TERMINAL
        and type(backend_end) is BackendEndProof
        and backend_end.backend_absent
        and backend_end.backend_pid == readback.backend_pid
        and backend_end.backend_start == readback.database_transaction_started
        and transaction.settlement_proof is readback.settlement
        and readback.manifest is qualification.trial_result
    )


def _consume_production_artifact_readbacks(
    artifacts: tuple[ProductionArtifactReadback, ...],
    *,
    transaction: BrokeredTransaction,
    settlement: BrokerSettlementProof,
    ledger: HelperEffectLedgerEvidence,
) -> None:
    expected_calls = tuple(
        record.call_index
        for record in ledger.records
        if record.method == "archive_capture" and record.result == "ok"
    )
    with _AUTHORITY_LOCK:
        states = tuple(_LIVE_ARTIFACT_READBACKS.get(value) for value in artifacts)
        groups = {
            state.group for state in states if type(state) is _ArtifactAuthorityState
        }
        valid = bool(
            len(artifacts) == len(expected_calls)
            and tuple(value.call_index for value in artifacts) == expected_calls
            and len(states) == len(artifacts)
            and len(groups) <= 1
            and all(
                type(state) is _ArtifactAuthorityState
                and state.observation is observation
                and state.transaction is transaction
                and state.settlement is settlement
                and state.ledger is ledger
                and state.ordinal == ordinal
                and state.count == len(artifacts)
                and state.snapshot_sha256 == observation.snapshot_sha256
                and state.owner_pid == os.getpid()
                and state.owner_thread is current_thread()
                and observation.transaction is transaction
                and observation.settlement is settlement
                and observation.ledger is ledger
                and _artifact_readback_facts_valid(observation)
                for ordinal, (observation, state) in enumerate(
                    zip(artifacts, states, strict=True)
                )
            )
        )
        if valid:
            for observation in artifacts:
                _LIVE_ARTIFACT_READBACKS.pop(observation, None)
    if not valid:
        raise ProductionOracleError("production artifact authority is unavailable")


def _business_proof_facts_valid(value: object) -> bool:
    if type(value) is not ProductionPixivBusinessProof:
        return False
    fields = {
        "candidate_digest": value.candidate_digest,
        "apex_domain_id": value.apex_domain_id,
        "subject_sha256": value.subject_sha256,
        "evidence_sha256": value.evidence_sha256,
        "readback_sha256": value.readback_sha256,
        "target_count": value.target_count,
        "new_table_count": value.new_table_count,
        "saved_row_count": value.saved_row_count,
        "artifact_count": value.artifact_count,
        "capture_count": value.capture_count,
        "crawl_plan_count": value.crawl_plan_count,
    }
    return bool(
        value._issuer is _BUSINESS_ISSUER
        and type(value.qualification) is QualificationPlanProbeEvidence
        and type(value.readback) is ProductionTrialReadbackProof
        and value.qualification.candidate_digest == value.candidate_digest
        and value.qualification.apex_domain_id == value.apex_domain_id
        and value.readback.snapshot_sha256 == value.readback_sha256
        and all(
            type(digest) is str and _SHA256_RE.fullmatch(digest) is not None
            for digest in (
                value.candidate_digest,
                value.subject_sha256,
                value.evidence_sha256,
                value.readback_sha256,
                value.snapshot_sha256,
            )
        )
        and type(value.apex_domain_id) is int
        and value.apex_domain_id > 0
        and type(value.target_count) is int
        and value.target_count == 3
        and all(
            type(counter) is int and counter >= minimum
            for counter, minimum in (
                (value.new_table_count, 1),
                (value.saved_row_count, 3),
                (value.artifact_count, 1),
                (value.capture_count, 1),
                (value.crawl_plan_count, 3),
            )
        )
        and value.artifact_count <= value.capture_count
        and value.snapshot_sha256 == _business_snapshot_sha256(fields)
        and value.owner_pid == os.getpid()
        and value.owner_thread is current_thread()
    )


def _business_snapshot_sha256(values: dict[str, object]) -> str:
    return _json_sha256({"profile": _BUSINESS_PROFILE, **values})


def _validate_pixiv_entry_urls(
    entry_urls: tuple[str, ...],
    *,
    subject: str,
) -> None:
    if type(entry_urls) is not tuple or len(entry_urls) != 3:
        raise ProductionOracleError("Pixiv entrypoint inventory is invalid")
    expected_suffixes = ("novels", "manga", "illustrations")
    for url, suffix in zip(entry_urls, expected_suffixes, strict=True):
        try:
            canonical = canonical_wire_url(url)
            expected = canonical_wire_url(
                f"https://www.pixiv.net/tags/{subject}/{suffix}"
            )
            parts = urlsplit(canonical)
        except (TypeError, ValueError) as exc:
            raise ProductionOracleError("Pixiv entrypoint is invalid") from exc
        if (
            canonical != expected
            or parts.scheme != "https"
            or parts.hostname != "www.pixiv.net"
            or parts.username is not None
            or parts.password is not None
            or parts.port not in {None, 443}
            or unquote(parts.path) != f"/tags/{subject}/{suffix}"
            or parts.query
            or parts.fragment
        ):
            raise ProductionOracleError("Pixiv entrypoint is invalid")


def _evaluate_pixiv_business_facts(
    *,
    qualification: QualificationPlanProbeEvidence,
    readback: ProductionTrialReadbackProof,
    artifacts: tuple[ProductionArtifactReadback, ...],
    subject: str,
) -> tuple[_SelectedWorkEvidence, ...]:
    manifest = qualification.trial_result
    if (
        len(manifest.items) != 3
        or tuple(item.entry for item in manifest.items) != (0, 1, 2)
        or len(readback.items) != 3
        or tuple(item.entry for item in readback.items) != (0, 1, 2)
    ):
        raise ProductionOracleError(
            "Pixiv trial must persist one representative per entrypoint"
        )
    records = _validated_network_records(qualification, readback=readback)
    listings = _qualified_pixiv_listings(
        qualification,
        records=records,
        subject=subject,
    )
    plan_identities = _qualified_plan_identities(qualification)
    artifact_by_capture = {
        (artifact.capture_kind, artifact.capture_id): artifact for artifact in artifacts
    }
    if len(artifact_by_capture) != len(artifacts):
        raise ProductionOracleError("Pixiv archive captures are duplicated")
    if any(
        record.method == "store_artifact" and record.result == "ok"
        for record in qualification.helper_effect_ledger.records
    ):
        raise ProductionOracleError(
            "Pixiv media must use archive_capture rather than bare artifacts"
        )

    selected: list[_SelectedWorkEvidence] = []
    used_captures: set[tuple[str, int]] = set()
    selected_work_ids: set[tuple[str, str]] = set()
    entry_plan_ids: set[int] = set()
    for index, (item, item_fact) in enumerate(
        zip(manifest.items, readback.items, strict=True)
    ):
        evidence, captures = _evaluate_pixiv_item(
            index=index,
            item=item,
            item_fact=item_fact,
            listing=tuple(listings[index].values()),
            records=records,
            artifact_by_capture=artifact_by_capture,
            plan_identities=plan_identities,
            readback=readback,
            subject=subject,
        )
        if (
            (evidence.kind, evidence.work_id) in selected_work_ids
            or evidence.plan_id in entry_plan_ids
            or used_captures.intersection(captures)
        ):
            raise ProductionOracleError("Pixiv representative evidence is reused")
        selected_work_ids.add((evidence.kind, evidence.work_id))
        entry_plan_ids.add(evidence.plan_id)
        used_captures.update(captures)
        selected.append(evidence)
    if used_captures != set(artifact_by_capture) or entry_plan_ids != {
        identity[0] for identity in plan_identities
    }:
        raise ProductionOracleError(
            "Pixiv persisted media or recurring plans contain redundancy"
        )
    return tuple(selected)


def _validated_network_records(
    qualification: QualificationPlanProbeEvidence,
    *,
    readback: ProductionTrialReadbackProof,
) -> tuple[HelperEffectRecord, ...]:
    records: list[HelperEffectRecord] = []
    for record in qualification.helper_effect_ledger.records:
        if record.method not in {
            "http.get",
            "http.post",
            "browser.fetch",
            "archive_capture",
        }:
            continue
        effect = record.effect
        if record.result != "ok":
            continue
        if (
            type(record) is not HelperEffectRecord
            or type(effect) is not HelperBackendEffect
            or effect.method != record.method
            or effect.requested_url is None
            or effect.final_url is None
            or effect.response_body is None
            or not _aware_datetime(record.started_at)
            or not _aware_datetime(record.finished_at)
            or not (
                readback.database_transaction_started
                <= record.started_at
                <= record.finished_at
                <= readback.database_clock_finished
            )
        ):
            raise ProductionOracleError("helper HTTP observation is invalid")
        records.append(record)
    return tuple(records)


def _qualified_pixiv_listings(
    qualification: QualificationPlanProbeEvidence,
    *,
    records: tuple[HelperEffectRecord, ...],
    subject: str,
) -> tuple[dict[str, PixivListingWork], ...]:
    entry_index = {
        canonical_wire_url(url): index
        for index, url in enumerate(qualification.entry_urls)
    }
    by_entry: list[dict[str, PixivListingWork]] = [{}, {}, {}]
    probe_counts = [0, 0, 0]
    phase_records: dict[str, list[HelperEffectRecord]] = {
        phase: [] for phase in qualification.phases
    }
    for record in records:
        if record.phase in phase_records:
            phase_records[record.phase].append(record)
        effect = record.effect
        assert effect is not None
        try:
            requested = canonical_wire_url(effect.requested_url)
        except (TypeError, ValueError):
            continue
        index = entry_index.get(requested)
        if index is None:
            continue
        _require_clean_http_effect(effect, requested_url=requested)
        works = parse_pixiv_listing(
            effect.response_body,
            kind=("novel", "manga", "illustration")[index],
            subject=subject,
        )
        for work in works:
            previous = by_entry[index].get(work.work_id)
            if previous is not None and previous != work:
                raise ProductionOracleError("Pixiv listing identity changed")
            by_entry[index][work.work_id] = work
    for phase, matching in phase_records.items():
        if len(matching) != 1:
            raise ProductionOracleError("qualification probe ledger is incomplete")
        effect = matching[0].effect
        assert effect is not None
        try:
            index = entry_index[canonical_wire_url(effect.requested_url)]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProductionOracleError(
                "qualification probe did not fetch a Pixiv entrypoint"
            ) from exc
        probe_counts[index] += 1
    if (
        tuple(probe_counts) != (2, 2, 2)
        or qualification.attempts_by_url != (2, 2, 2)
        or qualification.successes_by_url != (2, 2, 2)
        or any(not values for values in by_entry)
    ):
        raise ProductionOracleError("Pixiv listing qualification is incomplete")
    return tuple(by_entry)


def _qualified_plan_identities(
    qualification: QualificationPlanProbeEvidence,
) -> tuple[tuple[int, str, int], ...]:
    identities = qualification.plan_identities
    if (
        len(identities) != 6
        or identities[:3] != identities[3:]
        or len(set(identities[:3])) != 3
    ):
        raise ProductionOracleError("Pixiv recurring plan identity is invalid")
    ensured: set[tuple[int, str, int]] = set()
    ensured_calls = 0
    for record in qualification.helper_effect_ledger.records:
        if record.method != "ensure_crawl_plan" or record.result != "ok":
            continue
        effect = record.effect
        if (
            type(effect) is not HelperBackendEffect
            or not _positive_identifier(effect.plan_id)
            or type(effect.entrypoint) is not str
            or not effect.entrypoint
            or type(effect.interval_seconds) is not int
            or effect.interval_seconds <= 0
            or effect.apex_domain_id != qualification.apex_domain_id
        ):
            raise ProductionOracleError("crawl plan helper evidence is invalid")
        assert effect.plan_id is not None
        assert effect.interval_seconds is not None
        ensured_calls += 1
        ensured.add((effect.plan_id, effect.entrypoint, effect.interval_seconds))
    if ensured_calls != 3 or ensured != set(identities[:3]):
        raise ProductionOracleError(
            "active recurring plans differ from exact helper effects"
        )
    entry_index = {
        canonical_wire_url(url): index
        for index, url in enumerate(qualification.entry_urls)
    }
    checkpoint_maps: dict[str, dict[int, tuple[int, str, int]]] = {
        "before_trial": {},
        "after_trial": {},
    }
    for phase, identity in zip(
        qualification.phases,
        qualification.plan_identities,
        strict=True,
    ):
        matching = tuple(
            record
            for record in qualification.helper_effect_ledger.records
            if record.phase == phase
            and record.result == "ok"
            and record.method
            in {"http.get", "http.post", "browser.fetch", "archive_capture"}
        )
        if len(matching) != 1 or matching[0].effect is None:
            raise ProductionOracleError("crawl plan route evidence is incomplete")
        try:
            index = entry_index[canonical_wire_url(matching[0].effect.requested_url)]
            checkpoint = phase.rsplit("_", 1)[0]
            mapping = checkpoint_maps[checkpoint]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProductionOracleError("crawl plan route target is invalid") from exc
        if index in mapping:
            raise ProductionOracleError("crawl plan route target is duplicated")
        mapping[index] = identity
    expected_indexes = {0, 1, 2}
    if (
        set(checkpoint_maps["before_trial"]) != expected_indexes
        or checkpoint_maps["before_trial"] != checkpoint_maps["after_trial"]
    ):
        raise ProductionOracleError("recurring plan-to-entrypoint mapping changed")
    return tuple(checkpoint_maps["before_trial"][index] for index in range(3))


def _evaluate_pixiv_item(
    *,
    index: int,
    item: TrialEvidenceItem,
    item_fact: ReadbackItemFact,
    listing: tuple[PixivListingWork, ...],
    records: tuple[HelperEffectRecord, ...],
    artifact_by_capture: dict[tuple[str, int], ProductionArtifactReadback],
    plan_identities: tuple[tuple[int, str, int], ...],
    readback: ProductionTrialReadbackProof,
    subject: str,
) -> tuple[_SelectedWorkEvidence, set[tuple[str, int]]]:
    if (
        item.entry != index
        or item_fact.entry != index
        or item.owner is None
        or item.plan is None
    ):
        raise ProductionOracleError("Pixiv item semantic locators are incomplete")
    source_digest = _locator_value(item_fact, item.source).value_sha256
    source_matches = tuple(
        work
        for work in listing
        if source_digest in _source_identifier_hashes(work.work_id)
    )
    if len(source_matches) != 1:
        raise ProductionOracleError("Pixiv source locator is ambiguous")
    work = source_matches[0]
    owner_fact = _locator_value(item_fact, item.owner)
    if owner_fact.value_sha256 not in _source_identifier_hashes(work.owner_id):
        raise ProductionOracleError("Pixiv owner locator differs from listing")
    plan_fact = _locator_value(item_fact, item.plan)
    expected_plan = plan_identities[index]
    if plan_fact.value_sha256 != readback_value_sha256(expected_plan[0]):
        raise ProductionOracleError("Pixiv plan locator is invalid")
    plan_id = expected_plan[0]
    _require_item_alias_connectivity(item, item_fact)

    if index == 0:
        if work.kind != "novel":
            raise ProductionOracleError("Pixiv novel listing type differs")
        detail_record = _latest_pixiv_ajax_record(
            records,
            path=f"/ajax/novel/{work.work_id}",
        )
        detail_effect = detail_record.effect
        assert detail_effect is not None
        detail = parse_pixiv_novel_detail(
            detail_effect.response_body,
            work_id=work.work_id,
            owner_id=work.owner_id,
            subject=subject,
        )
        required_text = (detail.title, detail.content)
        expected_media = tuple(
            _ExpectedMedia(url, None)
            for url in (
                *((detail.cover_url,) if detail.cover_url is not None else ()),
                *(url for _image_id, url in detail.embedded_images),
            )
        )
    else:
        expected_type = 1 if index == 1 else work.illust_type
        if expected_type not in {0, 1, 2}:
            raise ProductionOracleError("Pixiv illustration listing type is invalid")
        if index == 1 and work.kind != "manga":
            raise ProductionOracleError("Pixiv manga listing type differs")
        if index == 2 and work.kind not in {"illustration", "ugoira"}:
            raise ProductionOracleError("Pixiv illustration listing type differs")
        detail_record = _latest_pixiv_ajax_record(
            records,
            path=f"/ajax/illust/{work.work_id}",
        )
        detail_effect = detail_record.effect
        assert detail_effect is not None
        detail = parse_pixiv_illust_detail(
            detail_effect.response_body,
            work_id=work.work_id,
            owner_id=work.owner_id,
            expected_illust_type=expected_type,
            subject=subject,
        )
        if work.page_count != detail.page_count:
            raise ProductionOracleError("Pixiv media page count changed")
        required_text = (
            (detail.title, detail.description)
            if detail.description
            else (detail.title,)
        )
        if expected_type == 2:
            metadata_record = _latest_pixiv_ajax_record(
                records,
                path=f"/ajax/illust/{work.work_id}/ugoira_meta",
            )
            metadata_effect = metadata_record.effect
            assert metadata_effect is not None
            metadata = parse_pixiv_ugoira_metadata(
                metadata_effect.response_body,
                work_id=work.work_id,
            )
            expected_media = (
                _ExpectedMedia(metadata.original_url, None, ugoira=metadata),
            )
        else:
            pages_record = _latest_pixiv_ajax_record(
                records,
                path=f"/ajax/illust/{work.work_id}/pages",
            )
            pages_effect = pages_record.effect
            assert pages_effect is not None
            pages = parse_pixiv_media_pages(
                pages_effect.response_body,
                expected_count=detail.page_count,
                work_id=work.work_id,
            )
            expected_media = tuple(
                _ExpectedMedia(
                    page.original_url,
                    (page.width, page.height),
                )
                for page in pages
            )

    _require_text_locators(item, item_fact, required=required_text)
    try:
        observed = item_fact.observed(item.observed)
    except KeyError as exc:
        raise ProductionOracleError("Pixiv item fetch time is unavailable") from exc
    if not (
        _aware_datetime(observed.value)
        and detail_record.finished_at
        <= observed.value
        <= readback.database_clock_finished
    ):
        raise ProductionOracleError("Pixiv item fetch time is stale")
    artifact_snapshots, capture_keys = _evaluate_media_inventory(
        item=item,
        item_fact=item_fact,
        expected=expected_media,
        artifact_by_capture=artifact_by_capture,
    )
    item_snapshot_sha256 = _json_sha256(
        {
            "entry": index,
            "work_id_sha256": _text_sha256(work.work_id),
            "owner_id_sha256": _text_sha256(work.owner_id),
            "kind": work.kind,
            "plan_id": plan_id,
            "detail_body_sha256": hashlib.sha256(
                detail_effect.response_body
            ).hexdigest(),
            "observed": observed.value.isoformat(),
            "text": [
                _locator_value(item_fact, locator).value_sha256 for locator in item.text
            ],
            "artifacts": list(artifact_snapshots),
        }
    )
    return (
        _SelectedWorkEvidence(
            entry=index,
            work_id=work.work_id,
            owner_id=work.owner_id,
            kind=work.kind,
            plan_id=plan_id,
            item_snapshot_sha256=item_snapshot_sha256,
            artifact_snapshots=artifact_snapshots,
        ),
        capture_keys,
    )


def _latest_pixiv_ajax_record(
    records: tuple[HelperEffectRecord, ...],
    *,
    path: str,
) -> HelperEffectRecord:
    matches: list[HelperEffectRecord] = []
    for record in records:
        if record.method not in {"http.get", "browser.fetch"}:
            continue
        effect = record.effect
        assert effect is not None
        try:
            requested = canonical_wire_url(effect.requested_url)
            parts = urlsplit(requested)
        except (TypeError, ValueError):
            continue
        if (
            parts.scheme == "https"
            and parts.hostname == "www.pixiv.net"
            and parts.username is None
            and parts.password is None
            and parts.port in {None, 443}
            and unquote(parts.path) == path
            and not parts.fragment
        ):
            _require_clean_http_effect(effect, requested_url=requested)
            matches.append(record)
    if not matches:
        raise ProductionOracleError("Pixiv AJAX evidence is unavailable")
    return max(matches, key=lambda value: value.call_index)


def _require_clean_http_effect(
    effect: HelperBackendEffect,
    *,
    requested_url: str,
) -> None:
    try:
        final_url = canonical_wire_url(effect.final_url)
    except (TypeError, ValueError) as exc:
        raise ProductionOracleError("Pixiv HTTP final URL is invalid") from exc
    if (
        canonical_wire_url(effect.requested_url) != requested_url
        or final_url != requested_url
        or type(effect.status_code) is not int
        or not 200 <= effect.status_code <= 299
        or type(effect.response_body) is not bytes
        or not effect.response_body
    ):
        raise ProductionOracleError("Pixiv HTTP response is not exact and successful")


def _source_identifier_hashes(value: str) -> frozenset[str]:
    hashes = {readback_value_sha256(value)}
    try:
        integer = int(value)
    except (TypeError, ValueError, OverflowError):
        pass
    else:
        if 0 < integer <= 2**63 - 1:
            hashes.add(readback_value_sha256(integer))
    return frozenset(hashes)


def _locator_value(item: ReadbackItemFact, locator: FieldLocator):
    try:
        return item.row(locator.row).value(locator.column)
    except KeyError as exc:
        raise ProductionOracleError("trial locator readback is unavailable") from exc


def _require_text_locators(
    item: TrialEvidenceItem,
    item_fact: ReadbackItemFact,
    *,
    required: tuple[str, ...],
) -> None:
    facts = tuple(_locator_value(item_fact, locator) for locator in item.text)
    if (
        len(facts) < len(required)
        or any(fact.is_null or fact.is_empty for fact in facts)
        or any(
            readback_value_sha256(value) not in {fact.value_sha256 for fact in facts}
            for value in required
        )
    ):
        raise ProductionOracleError("Pixiv primary text was not persisted exactly")


def _require_item_alias_connectivity(
    item: TrialEvidenceItem,
    item_fact: ReadbackItemFact,
) -> None:
    aliases = {alias for alias, _row in item.rows}
    graph = {alias: set() for alias in aliases}
    for locator, fact in zip(item.links, item_fact.links, strict=True):
        if (
            fact.left_row != locator.left.row
            or fact.left_column != locator.left.column
            or fact.right_row != locator.right.row
            or fact.right_column != locator.right.column
        ):
            raise ProductionOracleError("trial link readback differs from manifest")
        graph[locator.left.row].add(locator.right.row)
        graph[locator.right.row].add(locator.left.row)
    required_aliases = {
        item.source.row,
        item.owner.row if item.owner is not None else "",
        *(media.row for media in item.media),
    }
    reached = {item.source.row}
    pending = [item.source.row]
    while pending:
        alias = pending.pop()
        for neighbor in graph[alias] - reached:
            reached.add(neighbor)
            pending.append(neighbor)
    if not required_aliases.issubset(reached):
        raise ProductionOracleError("Pixiv owner/work/media rows are not linked")


def _evaluate_media_inventory(
    *,
    item: TrialEvidenceItem,
    item_fact: ReadbackItemFact,
    expected: tuple[_ExpectedMedia, ...],
    artifact_by_capture: dict[tuple[str, int], ProductionArtifactReadback],
) -> tuple[tuple[str, ...], set[tuple[str, int]]]:
    expected_urls = tuple(value.url for value in expected)
    if len(set(expected_urls)) != len(expected_urls) or len(item.media) != len(
        expected
    ):
        raise ProductionOracleError("Pixiv media inventory is incomplete")
    remaining = list(item.media)
    snapshots: list[str] = []
    capture_keys: set[tuple[str, int]] = set()
    for expected_media in expected:
        matching = tuple(
            locator
            for locator in remaining
            if _locator_value(item_fact, locator.url).value_sha256
            == readback_value_sha256(expected_media.url)
        )
        if len(matching) != 1:
            raise ProductionOracleError("Pixiv media URL locator is ambiguous")
        locator = matching[0]
        remaining.remove(locator)
        if locator.capture.kind != "get":
            raise ProductionOracleError("Pixiv media capture must be GET")
        capture_fact = _locator_value(item_fact, locator.capture.identifier)
        candidates = tuple(
            (key, observation)
            for key, observation in artifact_by_capture.items()
            if key[0] == "get"
            and capture_fact.value_sha256 == readback_value_sha256(key[1])
        )
        if len(candidates) != 1:
            raise ProductionOracleError("Pixiv media capture locator is ambiguous")
        capture_key, observation = candidates[0]
        if capture_key in capture_keys:
            raise ProductionOracleError("Pixiv media capture was reused")
        artifact_fact = _locator_value(item_fact, locator.artifact)
        if artifact_fact.value_sha256 != readback_value_sha256(observation.artifact_id):
            raise ProductionOracleError("Pixiv media artifact locator differs")
        _validate_media_observation(
            observation,
            expected=expected_media,
        )
        try:
            observed = item_fact.observed(locator.observed)
        except KeyError as exc:
            raise ProductionOracleError(
                "Pixiv media fetch time is unavailable"
            ) from exc
        if (
            observed.value != observation.capture_finished_at
            or observed.value_sha256
            != readback_value_sha256(observation.capture_finished_at)
        ):
            raise ProductionOracleError(
                "Pixiv media fetch time differs from persisted capture"
            )
        capture_keys.add(capture_key)
        snapshots.append(observation.snapshot_sha256)
    if remaining:
        raise ProductionOracleError("Pixiv media inventory contains redundancy")
    return tuple(snapshots), capture_keys


def _validate_media_observation(
    observation: ProductionArtifactReadback,
    *,
    expected: _ExpectedMedia,
) -> None:
    try:
        record = observation.ledger.records[observation.call_index - 1]
    except (IndexError, TypeError) as exc:
        raise ProductionOracleError(
            "Pixiv archive helper record is unavailable"
        ) from exc
    effect = record.effect
    backend_identity = observation.transaction.backend_identity
    try:
        normalized_content_type = normalize_persisted_content_type_identity(
            effect.content_type if effect is not None else None
        )
    except (TypeError, ValueError) as exc:
        raise ProductionOracleError("Pixiv media MIME is invalid") from exc
    if (
        type(effect) is not HelperBackendEffect
        or record.method != "archive_capture"
        or record.result != "ok"
        or effect.capture_kind != "get"
        or effect.capture_id != observation.capture_id
        or effect.artifact_id != observation.artifact_id
        or effect.url_id != observation.url_id
        or effect.request_artifact_id is not None
        or effect.response_artifact_id is not None
        or effect.requested_url != expected.url
        or effect.final_url != expected.url
        or observation.requested_url != expected.url
        or observation.final_url_override is not None
        or effect.status_code != observation.http_status
        or type(effect.status_code) is not int
        or not 200 <= effect.status_code <= 299
        or normalized_content_type != observation.content_type
        or effect.response_body != observation.payload
        or effect.persisted_finished_at != observation.capture_finished_at
        or not (
            observation.capture_started_at
            <= observation.capture_finished_at
            <= record.finished_at
        )
        or not (
            backend_identity is not None
            and _aware_datetime(backend_identity.backend_start)
            and backend_identity.backend_start
            <= observation.artifact_created_at
            <= record.finished_at
        )
        or observation.artifact_deleted
        or observation.capture_deleted
        or observation.url_deleted
        or not pixiv_referer_is_valid(effect.request_headers)
        or artifact_content_key(observation.payload).hex
        != UUID(observation.content_key).hex
    ):
        raise ProductionOracleError("Pixiv archived media evidence is inconsistent")
    if expected.ugoira is None:
        inspect_image_payload(
            observation.payload,
            content_type=observation.content_type,
            expected_dimensions=expected.dimensions,
        )
    else:
        inspect_ugoira_zip_payload(
            observation.payload,
            content_type=observation.content_type,
            metadata=expected.ugoira,
        )


def _work_query_matches(
    value: object,
    *,
    carrier: str,
    subject: str,
    kind: str,
) -> bool:
    if type(value) is not list or len(value) != 3:
        return False
    route, observed_carrier, raw_parameters = value
    if (
        route != "/ajax/search/works"
        or observed_carrier != carrier
        or type(raw_parameters) is not dict
        or _normalized_text(raw_parameters.get("word")) != subject
        or raw_parameters.get("order") != "date_d"
        or raw_parameters.get("mode") != "all"
        or raw_parameters.get("ai_type") not in {0, "0"}
        or raw_parameters.get("s_mode") != "s_tag_full"
        or raw_parameters.get("p") not in {1, "1"}
    ):
        return False
    return kind != "illustration" or raw_parameters.get("type") == "illust_and_ugoira"


def _pixiv_embedded_images(value: object) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if type(value) is not dict or len(value) > _MAX_EMBEDDED_IMAGES:
        raise ProductionOracleError("Pixiv novel embedded-image inventory is invalid")
    result: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    for image_id, raw_image in value.items():
        if (
            type(image_id) is not str
            or not image_id
            or len(image_id) > 128
            or not image_id.isprintable()
        ):
            raise ProductionOracleError(
                "Pixiv novel embedded-image identity is invalid"
            )
        if type(raw_image) is str:
            raw_url = raw_image
        elif type(raw_image) is dict:
            urls = raw_image.get("urls")
            raw_url = urls.get("original") if type(urls) is dict else None
        else:
            raw_url = None
        url = _pixiv_media_url(raw_url, label="Pixiv novel embedded image")
        if url in seen_urls:
            raise ProductionOracleError(
                "Pixiv novel embedded-image inventory is duplicated"
            )
        seen_urls.add(url)
        result.append((image_id, url))
    return tuple(result)


def _optional_pixiv_media_url(value: object, *, label: str) -> str | None:
    if value is None or value == "":
        return None
    return _pixiv_media_url(value, label=label)


def _pixiv_media_url(value: object, *, label: str) -> str:
    try:
        canonical = canonical_wire_url(value)
        parts = urlsplit(canonical)
    except (TypeError, ValueError) as exc:
        raise ProductionOracleError(f"{label} URL is invalid") from exc
    if (
        parts.scheme != "https"
        or parts.hostname not in _PIXIV_MEDIA_HOSTS
        or parts.username is not None
        or parts.password is not None
        or parts.port not in {None, 443}
        or not parts.path
        or parts.fragment
    ):
        raise ProductionOracleError(f"{label} URL is invalid")
    return canonical


def _pixiv_ajax_body(payload: bytes, *, label: str) -> dict[str, object]:
    body = _pixiv_ajax_value(payload, label=label)
    if type(body) is not dict:
        raise ProductionOracleError(f"{label} body is invalid")
    return body


def _pixiv_ajax_value(payload: bytes, *, label: str) -> object:
    document = _strict_json_bytes(payload, label=label)
    if (
        type(document) is not dict
        or document.get("error") is not False
        or "body" not in document
    ):
        raise ProductionOracleError(f"{label} response is invalid")
    return document["body"]


def _pixiv_tags_contain(value: object, subject: str, owner_id: str) -> bool:
    if (
        type(value) is not dict
        or type(subject) is not str
        or not subject
        or _source_id(value.get("authorId")) != owner_id
    ):
        return False
    raw_tags = value.get("tags")
    if type(raw_tags) is not list or len(raw_tags) > 10_000:
        return False
    wanted = _normalized_text(subject)
    return any(
        type(item) is dict
        and type(item.get("tag")) is str
        and _normalized_text(str(item["tag"])) == wanted
        for item in raw_tags
    )


def _strict_json_bytes(payload: bytes, *, label: str) -> object:
    return _strict_json_text(_utf8(payload, label=label), label=label)


def _strict_json_text(payload: str, *, label: str) -> object:
    try:
        size = len(payload.encode("utf-8"))
    except (AttributeError, UnicodeEncodeError) as exc:
        raise ProductionOracleError(f"{label} JSON is malformed") from exc
    if not payload or size > _MAX_JSON_BYTES:
        raise ProductionOracleError(f"{label} JSON exceeds its bound")
    try:
        return json.loads(
            payload,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=lambda _value: (_ for _ in ()).throw(
                ValueError("non-finite JSON value")
            ),
        )
    except (json.JSONDecodeError, ValueError, RecursionError, OverflowError) as exc:
        raise ProductionOracleError(f"{label} JSON is malformed") from exc


def _object_without_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _utf8(payload: bytes, *, label: str) -> str:
    if type(payload) is not bytes or not payload or len(payload) > _MAX_JSON_BYTES:
        raise ProductionOracleError(f"{label} payload is invalid")
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProductionOracleError(f"{label} payload is not UTF-8") from exc


def _mapping(value: object, key: str) -> dict[str, object]:
    if type(value) is not dict or type(value.get(key)) is not dict:
        raise ProductionOracleError("Pixiv response structure is invalid")
    return value[key]


def _source_id(value: object) -> str | None:
    if type(value) is int and 0 < value <= 2**63 - 1:
        rendered = str(value)
    elif type(value) is str:
        rendered = value
    else:
        return None
    return rendered if _DIGIT_ID_RE.fullmatch(rendered) is not None else None


def _optional_positive_int(value: object) -> int | None:
    return value if type(value) is int and 1 <= value <= 10_000 else None


def _normalized_text(value: object) -> str:
    if type(value) is not str:
        return ""
    normalized = unicodedata.normalize("NFC", value).strip()
    if not normalized or any(
        ord(character) < 0x20 and character not in {"\r", "\n", "\t"}
        for character in normalized
    ):
        return ""
    return normalized


def _complete_image_container(payload: bytes, *, media_type: str) -> bool:
    if media_type == "image/png":
        return bool(
            payload.startswith(b"\x89PNG\r\n\x1a\n")
            and len(payload) >= 20
            and payload[-8:-4] == b"IEND"
        )
    if media_type == "image/jpeg":
        return payload.startswith(b"\xff\xd8") and payload.endswith(b"\xff\xd9")
    if media_type == "image/gif":
        return payload[:6] in {b"GIF87a", b"GIF89a"} and payload.endswith(b";")
    if media_type == "image/webp":
        return bool(
            len(payload) >= 12
            and payload[:4] == b"RIFF"
            and payload[8:12] == b"WEBP"
            and int.from_bytes(payload[4:8], "little") + 8 == len(payload)
        )
    return False


def _json_sha256(value: object) -> str:
    try:
        payload = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ProductionOracleError("production proof is not canonical") from exc
    return hashlib.sha256(payload).hexdigest()


def _text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _aware_datetime(value: object) -> bool:
    return bool(
        type(value) is datetime
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _positive_identifier(value: object) -> bool:
    return bool(type(value) is int and value > 0)


def _prepare_authority_fork() -> None:
    _AUTHORITY_LOCK.acquire()


def _finish_authority_fork_parent() -> None:
    _AUTHORITY_LOCK.release()


def _clear_inherited_authority() -> None:
    global _AUTHORITY_LOCK
    _LIVE_ARTIFACT_READBACKS.clear()
    _LIVE_BUSINESS_PROOFS.clear()
    _AUTHORITY_LOCK = Lock()


os.register_at_fork(
    before=_prepare_authority_fork,
    after_in_parent=_finish_authority_fork_parent,
    after_in_child=_clear_inherited_authority,
)


__all__ = [
    "FieldLocator",
    "ImageProof",
    "PixivIllustDetail",
    "PixivListingWork",
    "PixivMediaPage",
    "PixivNovelDetail",
    "PixivUgoiraFrame",
    "PixivUgoiraMetadata",
    "ProductionArtifactReadback",
    "ProductionOracleError",
    "ProductionPixivBusinessProof",
    "TrialEvidenceManifest",
    "TrialEvidenceManifestError",
    "UgoiraZipProof",
    "consume_production_pixiv_business_proof",
    "evaluate_production_pixiv_business",
    "inspect_image_payload",
    "inspect_ugoira_zip_payload",
    "normalized_content_text",
    "parse_pixiv_illust_detail",
    "parse_pixiv_listing",
    "parse_pixiv_media_pages",
    "parse_pixiv_novel_detail",
    "parse_pixiv_ugoira_metadata",
    "parse_trial_evidence_manifest",
    "pixiv_referer_is_valid",
    "prove_production_artifact_readbacks",
    "revoke_production_artifact_readbacks",
    "revoke_production_pixiv_business_proof",
]
