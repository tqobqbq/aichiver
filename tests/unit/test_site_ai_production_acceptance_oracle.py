from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from io import BytesIO
import hashlib
import json
import os
from threading import Lock, current_thread
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from webarchiver.artifact_identity import artifact_content_key
from webarchiver.site_ai.db_broker import (
    BackendEndProof,
    BrokerSettlementProof,
    TransactionState,
)
from webarchiver.site_ai.db_broker_transaction import (
    BrokeredTransaction,
    BrokerPhase,
)
from webarchiver.site_ai.helper_rpc import (
    HelperBackendEffect,
    HelperEffectLedgerEvidence,
    HelperEffectRecord,
)
from webarchiver.site_ai.host_validation_qualification import (
    QualificationPlanProbeEvidence,
)
import webarchiver.site_ai.production_acceptance_oracle as oracle
from webarchiver.site_ai.production_acceptance_oracle import (
    ProductionOracleError,
    PixivUgoiraFrame,
    PixivUgoiraMetadata,
    ProductionArtifactReadback,
    inspect_image_payload,
    inspect_ugoira_zip_payload,
    normalized_content_text,
    parse_pixiv_illust_detail,
    parse_pixiv_listing,
    parse_pixiv_media_pages,
    parse_pixiv_novel_detail,
    parse_pixiv_ugoira_metadata,
    pixiv_referer_is_valid,
)
from webarchiver.site_ai.production_trial_readback import ProductionTrialReadbackProof
from webarchiver.site_ai.trial_evidence_manifest import (
    TrialEvidenceManifest,
    parse_trial_evidence_manifest,
)

SUBJECT = "マリア様がみてる"


def _manifest() -> dict[str, object]:
    items: list[dict[str, object]] = []
    for entry in range(3):
        rows: dict[str, object] = {
            "i": {"table": "candidate_items", "key": {"id": entry + 1}},
            "o": {"table": "candidate_owners", "key": {"id": entry + 10}},
        }
        media: list[dict[str, object]] = []
        if entry:
            rows["m"] = {
                "table": "candidate_media",
                "key": {"id": entry + 20},
            }
            media.append(
                {
                    "row": "m",
                    "url": ["m", "source_url"],
                    "artifact": ["m", "artifact_id"],
                    "capture": {"kind": "get", "id": ["m", "capture_id"]},
                    "observed": ["m", "fetched_at"],
                }
            )
        items.append(
            {
                "entry": entry,
                "rows": rows,
                "source": ["i", "source_id"],
                "owner": ["o", "source_id"],
                "observed": ["i", "fetched_at"],
                "text": [["i", "body"]] if entry == 0 else [],
                "media": media,
                "links": [[["i", "owner_id"], ["o", "id"]]],
                "plan": ["i", "plan_id"],
            }
        )
    return {"v": 1, "items": items}


def _ajax(body: object) -> bytes:
    return json.dumps(
        {"error": False, "message": "", "body": body},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()


def _listing(
    kind: str,
    works: list[dict[str, object]],
    *,
    carrier: str | None = None,
    word: str = SUBJECT,
) -> bytes:
    expected_carrier, category = {
        "novel": ("Novel", "novel"),
        "manga": ("Manga", "manga"),
        "illustration": ("IllustAndUgoira", "illust"),
    }[kind]
    parameters: dict[str, object] = {
        "word": word,
        "order": "date_d",
        "mode": "all",
        "p": "1",
        "ai_type": "0",
        "s_mode": "s_tag_full",
    }
    if kind == "illustration":
        parameters["type"] = "illust_and_ugoira"
    document = {
        "props": {
            "pageProps": {
                "dehydratedState": {
                    "queries": [
                        {
                            "queryKey": [
                                "/ajax/search/works",
                                carrier or expected_carrier,
                                parameters,
                            ],
                            "state": {"data": {category: {"data": works}}},
                        }
                    ]
                }
            }
        }
    }
    encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    return (
        '<!doctype html><script id="__NEXT_DATA__" type="application/json">'
        + encoded
        + "</script>"
    ).encode()


def _tags(owner_id: str) -> dict[str, object]:
    return {
        "authorId": owner_id,
        "tags": [{"tag": SUBJECT}, {"tag": "another"}],
    }


def test_oracle_reuses_the_single_site_neutral_locator_contract() -> None:
    parsed = parse_trial_evidence_manifest(_manifest(), entry_count=3)

    assert type(parsed) is TrialEvidenceManifest
    assert tuple(item.entry for item in parsed.items) == (0, 1, 2)
    assert parsed.items[1].media[0].capture.kind == "get"
    assert parsed.items[0].row("i").key == (("id", 1),)


def test_pixiv_listing_requires_exact_carrier_subject_and_collection_shape() -> None:
    novel = parse_pixiv_listing(
        _listing(
            "novel",
            [
                {
                    "id": "101",
                    "userId": "201",
                    "pageCount": 2,
                    "tags": [SUBJECT, "another"],
                },
                {"id": "102", "userId": "202", "tags": ["unrelated"]},
            ],
        ),
        kind="novel",
        subject=SUBJECT,
    )
    assert [(item.work_id, item.owner_id, item.kind) for item in novel] == [
        ("101", "201", "novel")
    ]

    with pytest.raises(ProductionOracleError):
        parse_pixiv_listing(
            _listing("novel", [], carrier="Manga"),
            kind="novel",
            subject=SUBJECT,
        )
    with pytest.raises(ProductionOracleError):
        parse_pixiv_listing(
            _listing("novel", [], word="different"),
            kind="novel",
            subject=SUBJECT,
        )


def test_pixiv_novel_detail_rederives_identity_text_cover_and_embedded_media() -> None:
    detail = parse_pixiv_novel_detail(
        _ajax(
            {
                "id": "101",
                "userId": "201",
                "title": "A title",
                "content": "full\r\ntext",
                "coverUrl": "https://i.pximg.net/c/cover/101.jpg",
                "textEmbeddedImages": {
                    "501": {
                        "urls": {"original": "https://i.pximg.net/img-original/501.png"}
                    }
                },
                "tags": _tags("201"),
            }
        ),
        work_id="101",
        owner_id="201",
        subject=SUBJECT,
    )

    assert detail.content == "full\r\ntext"
    assert detail.cover_url == "https://i.pximg.net/c/cover/101.jpg"
    assert detail.embedded_images == (
        ("501", "https://i.pximg.net/img-original/501.png"),
    )

    with pytest.raises(ProductionOracleError):
        parse_pixiv_novel_detail(
            _ajax(
                {
                    "id": "101",
                    "userId": "201",
                    "title": "A title",
                    "content": "full text",
                    "coverUrl": None,
                    "textEmbeddedImages": None,
                    "tags": _tags("999"),
                }
            ),
            work_id="101",
            owner_id="201",
            subject=SUBJECT,
        )


def test_pixiv_manga_illustration_and_ugoira_types_are_not_conflated() -> None:
    manga = parse_pixiv_listing(
        _listing(
            "manga",
            [
                {
                    "id": "301",
                    "userId": "401",
                    "illustType": 1,
                    "pageCount": 2,
                    "tags": [SUBJECT],
                },
                {
                    "id": "302",
                    "userId": "402",
                    "illustType": 0,
                    "pageCount": 1,
                    "tags": [SUBJECT],
                },
            ],
        ),
        kind="manga",
        subject=SUBJECT,
    )
    assert tuple(item.work_id for item in manga) == ("301",)

    illustrations = parse_pixiv_listing(
        _listing(
            "illustration",
            [
                {
                    "id": "501",
                    "userId": "601",
                    "illustType": 0,
                    "pageCount": 1,
                    "tags": [SUBJECT],
                },
                {
                    "id": "502",
                    "userId": "602",
                    "illustType": 2,
                    "pageCount": 1,
                    "tags": [SUBJECT],
                },
            ],
        ),
        kind="illustration",
        subject=SUBJECT,
    )
    assert tuple(item.kind for item in illustrations) == ("illustration", "ugoira")

    detail = parse_pixiv_illust_detail(
        _ajax(
            {
                "id": "301",
                "illustId": "301",
                "userId": "401",
                "illustType": 1,
                "pageCount": 2,
                "title": "Manga title",
                "description": "description",
                "tags": _tags("401"),
            }
        ),
        work_id="301",
        owner_id="401",
        expected_illust_type=1,
        subject=SUBJECT,
    )
    assert detail.page_count == 2


def test_pixiv_media_inventory_requires_exact_work_pages_and_dimensions() -> None:
    pages = parse_pixiv_media_pages(
        _ajax(
            [
                {
                    "urls": {"original": "https://i.pximg.net/a/301_p0.jpg"},
                    "width": 100,
                    "height": 200,
                },
                {
                    "urls": {"original": "https://i.pximg.net/a/301_p1.png"},
                    "width": 300,
                    "height": 400,
                },
            ]
        ),
        expected_count=2,
        work_id="301",
    )
    assert tuple((page.width, page.height) for page in pages) == (
        (100, 200),
        (300, 400),
    )

    with pytest.raises(ProductionOracleError):
        parse_pixiv_media_pages(
            _ajax(
                [
                    {
                        "urls": {"original": "https://i.pximg.net/a/other_p0.jpg"},
                        "width": 1,
                        "height": 1,
                    }
                ]
            ),
            expected_count=1,
            work_id="301",
        )


def test_selected_ugoira_requires_bounded_exact_metadata() -> None:
    metadata = parse_pixiv_ugoira_metadata(
        _ajax(
            {
                "originalSrc": "https://i.pximg.net/img-zip-ugoira/502_ugoira1920x1080.zip",
                "src": "https://i.pximg.net/img-zip-ugoira/502_ugoira600x600.zip",
                "mime_type": "image/jpeg",
                "frames": [
                    {"file": "000000.jpg", "delay": 60},
                    {"file": "000001.jpg", "delay": 80},
                ],
            }
        ),
        work_id="502",
    )
    assert tuple(frame.delay_ms for frame in metadata.frames) == (60, 80)

    with pytest.raises(ProductionOracleError):
        parse_pixiv_ugoira_metadata(
            _ajax(
                {
                    "originalSrc": "https://i.pximg.net/img-zip-ugoira/502_ugoira.zip",
                    "src": None,
                    "mime_type": "image/jpeg",
                    "frames": [{"file": "../escape.jpg", "delay": 60}],
                }
            ),
            work_id="502",
        )


def test_image_decoder_dimensions_and_pixiv_referer_are_independent_proofs() -> None:
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    proof = inspect_image_payload(
        png,
        content_type="image/png",
        expected_dimensions=(1, 1),
    )
    assert (proof.image_format, proof.width, proof.height) == ("PNG", 1, 1)

    with pytest.raises(ProductionOracleError):
        inspect_image_payload(png, content_type="image/jpeg")
    with pytest.raises(ProductionOracleError):
        inspect_image_payload(
            png,
            content_type="image/png",
            expected_dimensions=(2, 1),
        )
    with pytest.raises(ProductionOracleError):
        inspect_image_payload(png[:-4], content_type="image/png")

    assert pixiv_referer_is_valid((("Referer", "https://www.pixiv.net/"),))
    assert pixiv_referer_is_valid((("referer", "https://www.pixiv.net/artworks/123"),))
    assert not pixiv_referer_is_valid((("Referer", "https://pixiv.example/"),))
    assert not pixiv_referer_is_valid(
        (
            ("Referer", "https://www.pixiv.net/"),
            ("referer", "https://www.pixiv.net/"),
        )
    )


def test_oracle_text_normalization_is_lossless_and_finite() -> None:
    assert normalized_content_text(" A\r\nB ") == "A\nB"
    assert normalized_content_text(None) is None


def _ugoira_zip(*names: str) -> bytes:
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    output = BytesIO()
    with ZipFile(output, mode="w", compression=ZIP_DEFLATED) as archive:
        for name in names:
            archive.writestr(name, png)
    return output.getvalue()


def test_ugoira_zip_requires_exact_ordered_complete_decodable_frames() -> None:
    metadata = PixivUgoiraMetadata(
        original_url="https://i.pximg.net/a/502_ugoira.zip",
        preview_url=None,
        frame_mime_type="image/png",
        frames=(
            PixivUgoiraFrame("000000.png", 60),
            PixivUgoiraFrame("000001.png", 80),
        ),
    )
    proof = inspect_ugoira_zip_payload(
        _ugoira_zip("000000.png", "000001.png"),
        content_type="application/zip",
        metadata=metadata,
    )

    assert proof.frame_count == 2
    assert proof.uncompressed_bytes > 0

    with pytest.raises(ProductionOracleError, match="inventory"):
        inspect_ugoira_zip_payload(
            _ugoira_zip("000001.png", "000000.png"),
            content_type="application/zip",
            metadata=metadata,
        )
    with pytest.raises(ProductionOracleError, match="inventory"):
        inspect_ugoira_zip_payload(
            _ugoira_zip("000000.png"),
            content_type="application/zip",
            metadata=metadata,
        )
    with pytest.raises(ProductionOracleError, match="MIME|invalid"):
        inspect_ugoira_zip_payload(
            _ugoira_zip("000000.png", "000001.png"),
            content_type="image/png",
            metadata=metadata,
        )


_AUTHORITY_STARTED = datetime(2026, 8, 14, 12, 0, tzinfo=UTC)
_AUTHORITY_PID = 42311


def _authority_inputs():
    transaction = object.__new__(BrokeredTransaction)
    transaction._state_lock = Lock()
    transaction._state = TransactionState.ROLLED_BACK
    transaction._phase = BrokerPhase.TERMINAL
    transaction._identity = SimpleNamespace(
        backend_pid=_AUTHORITY_PID,
        backend_start=_AUTHORITY_STARTED,
    )
    settlement = BrokerSettlementProof(
        broker_id="a" * 32,
        db_backend_pid=_AUTHORITY_PID,
        ingress_sealed=True,
        rpc_thread_stopped=True,
        active_requests=0,
        had_inflight_at_seal=False,
        commit_forbidden=False,
    )
    transaction._settlement_proof = settlement
    transaction._backend_end_proof = BackendEndProof(
        backend_pid=_AUTHORITY_PID,
        terminate_requested=False,
        backend_absent=True,
        application_name="wa_oracle_test",
        backend_start=_AUTHORITY_STARTED,
    )

    broker = SimpleNamespace()
    ledger = object.__new__(HelperEffectLedgerEvidence)
    for name, value in {
        "broker": broker,
        "broker_id": "b" * 32,
        "backend_id": "c" * 32,
        "records": (),
        "total_body_bytes": 0,
        "owner_pid": os.getpid(),
        "owner_thread": current_thread(),
        "issuer": object(),
    }.items():
        object.__setattr__(ledger, name, value)
    invocation = SimpleNamespace(_helper=broker)
    manifest = parse_trial_evidence_manifest(_manifest(), entry_count=3)
    qualification = object.__new__(QualificationPlanProbeEvidence)
    for name, value in {
        "invocation": invocation,
        "transaction": transaction,
        "candidate_digest": "d" * 64,
        "apex_domain_id": 17,
        "entry_urls": (
            f"https://www.pixiv.net/tags/{SUBJECT}/novels",
            f"https://www.pixiv.net/tags/{SUBJECT}/manga",
            f"https://www.pixiv.net/tags/{SUBJECT}/illustrations",
        ),
        "attempts_by_url": (2, 2, 2),
        "successes_by_url": (2, 2, 2),
        "phases": tuple(
            f"{checkpoint}_{index}"
            for checkpoint in ("before_trial", "after_trial")
            for index in range(1, 4)
        ),
        "plan_identities": (),
        "trial_result": manifest,
        "helper_effect_ledger": ledger,
        "owner_pid": os.getpid(),
        "owner_thread": current_thread(),
        "issuer": object(),
    }.items():
        object.__setattr__(qualification, name, value)
    readback = object.__new__(ProductionTrialReadbackProof)
    for name, value in {
        "transaction": transaction,
        "settlement": settlement,
        "manifest": manifest,
        "backend_pid": _AUTHORITY_PID,
        "database_transaction_started": _AUTHORITY_STARTED,
        "snapshot_sha256": "e" * 64,
        "owner_pid": os.getpid(),
        "owner_thread": current_thread(),
    }.items():
        object.__setattr__(readback, name, value)
    return transaction, settlement, ledger, qualification, readback


def test_business_input_identity_rejects_wrong_manifest_ledger_and_target() -> None:
    _transaction, _settlement, ledger, qualification, readback = _authority_inputs()

    oracle._validate_business_inputs(
        qualification=qualification,
        readback=readback,
        artifacts=(),
        subject=SUBJECT,
    )

    original_manifest = readback.manifest
    object.__setattr__(
        readback,
        "manifest",
        parse_trial_evidence_manifest(_manifest(), entry_count=3),
    )
    with pytest.raises(ProductionOracleError, match="identity"):
        oracle._validate_business_inputs(
            qualification=qualification,
            readback=readback,
            artifacts=(),
            subject=SUBJECT,
        )
    object.__setattr__(readback, "manifest", original_manifest)

    object.__setattr__(ledger, "owner_pid", os.getpid() + 1)
    with pytest.raises(ProductionOracleError, match="identity"):
        oracle._validate_business_inputs(
            qualification=qualification,
            readback=readback,
            artifacts=(),
            subject=SUBJECT,
        )
    object.__setattr__(ledger, "owner_pid", os.getpid())

    urls = qualification.entry_urls
    object.__setattr__(qualification, "entry_urls", (*urls[:2], urls[1]))
    with pytest.raises(ProductionOracleError, match="entrypoint"):
        oracle._validate_business_inputs(
            qualification=qualification,
            readback=readback,
            artifacts=(),
            subject=SUBJECT,
        )


def _unchecked_effect(**values: object) -> HelperBackendEffect:
    effect = object.__new__(HelperBackendEffect)
    for name, value in values.items():
        object.__setattr__(effect, name, value)
    return effect


def test_plan_identity_is_bound_to_same_entry_in_both_checkpoints() -> None:
    _transaction, _settlement, ledger, qualification, _readback = _authority_inputs()
    plans = ((11, "novel", 3600), (12, "manga", 3600), (13, "illust", 3600))
    object.__setattr__(qualification, "plan_identities", plans + plans)
    ensured = tuple(
        SimpleNamespace(
            method="ensure_crawl_plan",
            result="ok",
            phase="prepare",
            effect=_unchecked_effect(
                plan_id=plan_id,
                entrypoint=entrypoint,
                interval_seconds=interval,
                apex_domain_id=qualification.apex_domain_id,
            ),
        )
        for plan_id, entrypoint, interval in plans
    )
    urls = qualification.entry_urls
    mapped_indexes = (2, 0, 1, 2, 0, 1)
    probes = tuple(
        SimpleNamespace(
            method="http.get",
            result="ok",
            phase=phase,
            effect=_unchecked_effect(requested_url=urls[index]),
        )
        for phase, index in zip(
            qualification.phases,
            mapped_indexes,
            strict=True,
        )
    )
    object.__setattr__(ledger, "records", ensured + probes)

    assert oracle._qualified_plan_identities(qualification) == (
        plans[1],
        plans[2],
        plans[0],
    )

    changed = list(probes)
    changed[3] = SimpleNamespace(
        method="http.get",
        result="ok",
        phase=qualification.phases[3],
        effect=_unchecked_effect(requested_url=urls[0]),
    )
    object.__setattr__(ledger, "records", ensured + tuple(changed))
    with pytest.raises(ProductionOracleError, match="mapping changed|duplicated"):
        oracle._qualified_plan_identities(qualification)


def _artifact_authority():
    transaction, settlement, ledger, _qualification, _readback = _authority_inputs()
    payload = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    record = HelperEffectRecord(
        call_index=1,
        phase="trial",
        method="archive_capture",
        started_at=_AUTHORITY_STARTED + timedelta(seconds=1),
        finished_at=_AUTHORITY_STARTED + timedelta(seconds=2),
        result="ok",
        requested_url="https://i.pximg.net/a/1.png",
        effect=None,
    )
    object.__setattr__(ledger, "records", (record,))
    values = {
        "call_index": 1,
        "artifact_id": 31,
        "content_key": str(artifact_content_key(payload)),
        "file_id": 2,
        "offset": 0,
        "size_bytes": len(payload),
        "file_written_bytes": len(payload),
        "artifact_deleted": False,
        "artifact_created_at": _AUTHORITY_STARTED + timedelta(seconds=1),
        "capture_kind": "get",
        "capture_id": 41,
        "capture_artifact_id": 31,
        "request_artifact_id": None,
        "response_artifact_id": None,
        "url_id": 51,
        "requested_url": "https://i.pximg.net/a/1.png",
        "capture_started_at": _AUTHORITY_STARTED + timedelta(seconds=1),
        "capture_finished_at": _AUTHORITY_STARTED + timedelta(seconds=2),
        "http_status": 200,
        "content_type": "image/png",
        "capture_deleted": False,
        "final_url_override": None,
        "url_deleted": False,
        "payload": payload,
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
    }
    observation = ProductionArtifactReadback(
        transaction=transaction,
        settlement=settlement,
        ledger=ledger,
        snapshot_sha256=oracle._artifact_snapshot_sha256(values),
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        _issuer=oracle._ARTIFACT_ISSUER,
        **values,
    )
    group = object()
    oracle._LIVE_ARTIFACT_READBACKS[observation] = oracle._ArtifactAuthorityState(
        observation=observation,
        transaction=transaction,
        settlement=settlement,
        ledger=ledger,
        group=group,
        ordinal=0,
        count=1,
        snapshot_sha256=observation.snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
    )
    return transaction, settlement, ledger, observation


def test_artifact_authority_is_exact_tamper_evident_and_one_use() -> None:
    transaction, settlement, ledger, observation = _artifact_authority()
    other_ledger = object.__new__(HelperEffectLedgerEvidence)
    object.__setattr__(other_ledger, "records", ledger.records)
    with pytest.raises(ProductionOracleError, match="authority"):
        oracle._consume_production_artifact_readbacks(
            (observation,),
            transaction=transaction,
            settlement=settlement,
            ledger=other_ledger,
        )

    oracle._consume_production_artifact_readbacks(
        (observation,),
        transaction=transaction,
        settlement=settlement,
        ledger=ledger,
    )
    with pytest.raises(ProductionOracleError, match="authority"):
        oracle._consume_production_artifact_readbacks(
            (observation,),
            transaction=transaction,
            settlement=settlement,
            ledger=ledger,
        )

    transaction, settlement, ledger, observation = _artifact_authority()
    object.__setattr__(observation, "payload", observation.payload + b"tamper")
    with pytest.raises(ProductionOracleError, match="authority"):
        oracle._consume_production_artifact_readbacks(
            (observation,),
            transaction=transaction,
            settlement=settlement,
            ledger=ledger,
        )
    oracle.revoke_production_artifact_readbacks((observation,))


def test_business_projection_is_exact_owner_bound_and_one_use() -> None:
    _transaction, _settlement, _ledger, qualification, readback = _authority_inputs()
    values = {
        "candidate_digest": qualification.candidate_digest,
        "apex_domain_id": qualification.apex_domain_id,
        "subject_sha256": "1" * 64,
        "evidence_sha256": "2" * 64,
        "readback_sha256": readback.snapshot_sha256,
        "target_count": 3,
        "new_table_count": 2,
        "saved_row_count": 9,
        "artifact_count": 3,
        "capture_count": 3,
        "crawl_plan_count": 3,
    }
    proof = oracle.ProductionPixivBusinessProof(
        qualification=qualification,
        readback=readback,
        snapshot_sha256=oracle._business_snapshot_sha256(values),
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        _issuer=oracle._BUSINESS_ISSUER,
        **values,
    )
    oracle._LIVE_BUSINESS_PROOFS[proof] = oracle._BusinessAuthorityState(
        proof=proof,
        qualification=qualification,
        readback=readback,
        snapshot_sha256=proof.snapshot_sha256,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
    )

    observation = oracle.consume_production_pixiv_business_proof(
        proof,
        qualification=qualification,
        readback=readback,
    )
    assert observation.durable_content
    assert observation.artifact_count == 3
    with pytest.raises(ProductionOracleError, match="unavailable"):
        oracle.consume_production_pixiv_business_proof(
            proof,
            qualification=qualification,
            readback=readback,
        )
