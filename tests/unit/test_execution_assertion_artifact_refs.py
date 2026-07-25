from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import xxhash
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import Artifact, ArtifactFile
from webarchiver.db.session import Base
from webarchiver.site_ai.execution_assertions import (
    _decoded_artifact_html,
    artifact_exists,
    artifact_id_from_ref,
    records_with_codec_extraction,
)
from webarchiver.site_ai.errors import SiteAiArtifactIntegrityError


class _Storage:
    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads

    def get_bytes(self, key: str) -> bytes:
        return self.payloads[key]


def _artifact(
    *,
    artifact_id: int,
    file_id: int,
    offset: int,
    payload: bytes,
) -> Artifact:
    return Artifact(
        id=artifact_id,
        file_id=file_id,
        offset=offset,
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
    )


def test_pack_reference_resolves_coordinates_instead_of_artifact_primary_key() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    valid_payload = b"valid"
    decoy_payload = b"decoy"
    valid_path = "artifact-pack://7/3/5"
    storage = _Storage(
        {
            valid_path: valid_payload,
            # Bytes at an unowned range cannot make the reference valid.
            "artifact-pack://7/0/5": valid_payload,
            "artifact-pack://99/0/5": decoy_payload,
        }
    )
    try:
        db.add_all(
            [
                ArtifactFile(id=7, written_bytes=8),
                ArtifactFile(id=99, written_bytes=5),
                # This row made the old file-id-as-artifact-id check a false
                # positive for every artifact-pack://7/... reference.
                _artifact(
                    artifact_id=7,
                    file_id=99,
                    offset=0,
                    payload=decoy_payload,
                ),
                # The URI's real owner deliberately has a different PK.
                _artifact(
                    artifact_id=42,
                    file_id=7,
                    offset=3,
                    payload=valid_payload,
                ),
            ]
        )
        db.commit()

        assert artifact_id_from_ref(valid_path) is None
        assert artifact_id_from_ref(valid_path, db=db) == 42
        assert artifact_exists(
            db,
            valid_path,
            artifact_storage_factory=lambda: storage,
        )
        assert not artifact_exists(
            db,
            "artifact-pack://7/0/5",
            artifact_storage_factory=lambda: storage,
        )
    finally:
        db.close()
        engine.dispose()


def test_combined_artifact_id_and_pack_path_must_name_the_same_active_row() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    payload = b"bound"
    storage_path = "artifact-pack://5/11/5"
    storage = _Storage({storage_path: payload})
    try:
        db.add(ArtifactFile(id=5, written_bytes=16))
        db.add(
            _artifact(
                artifact_id=31,
                file_id=5,
                offset=11,
                payload=payload,
            )
        )
        db.commit()

        matching = {"artifact_id": 31, "storage_path": storage_path}
        mismatched = {"artifact_id": 32, "storage_path": storage_path}
        assert artifact_id_from_ref(matching, db=db) == 31
        assert artifact_exists(
            db,
            matching,
            artifact_storage_factory=lambda: storage,
        )
        assert artifact_id_from_ref(mismatched, db=db) is None
        assert not artifact_exists(
            db,
            mismatched,
            artifact_storage_factory=lambda: storage,
        )

        db.get(Artifact, 31).is_deleted = True
        db.commit()
        assert artifact_id_from_ref(storage_path, db=db) is None
        assert not artifact_exists(
            db,
            matching,
            artifact_storage_factory=lambda: storage,
        )
    finally:
        db.close()
        engine.dispose()


def test_codec_merge_resolves_pack_reference_through_database_coordinates() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    payload = b"codec"
    storage_path = "artifact-pack://8/13/5"
    try:
        db.add(ArtifactFile(id=8, written_bytes=18))
        db.add(
            _artifact(
                artifact_id=73,
                file_id=8,
                offset=13,
                payload=payload,
            )
        )
        db.commit()

        merged = records_with_codec_extraction(
            [{"source_url": "https://example.com/item"}],
            {"extracted": {"title": "Item"}},
            db=db,
            payload={"artifact_id": storage_path},
            url="https://example.com/item",
            script_id=11,
            codec_owned_fields=("title",),
        )

        assert merged[0]["artifact_refs"]["useful_payload"] == {
            "artifact_id": 73,
            "script_id": 11,
            "kind": "site_ai_useful_artifact",
        }
    finally:
        db.close()
        engine.dispose()


def test_artifact_existence_fails_closed_on_missing_truncated_or_wrong_bytes() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    payload = b"integrity"
    storage_path = "artifact-pack://3/2/9"
    storage = _Storage({storage_path: payload})
    try:
        db.add(ArtifactFile(id=3, written_bytes=11))
        db.add(
            _artifact(
                artifact_id=17,
                file_id=3,
                offset=2,
                payload=payload,
            )
        )
        db.commit()

        assert artifact_exists(
            db,
            17,
            artifact_storage_factory=lambda: storage,
        )
        storage.payloads[storage_path] = b"x" * len(payload)
        assert not artifact_exists(
            db,
            17,
            artifact_storage_factory=lambda: storage,
        )
        storage.payloads[storage_path] = payload[:-1]
        assert not artifact_exists(
            db,
            storage_path,
            artifact_storage_factory=lambda: storage,
        )
        storage.payloads.clear()
        assert not artifact_exists(
            db,
            storage_path,
            artifact_storage_factory=lambda: storage,
        )
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize("failure_at", ["factory", "read"])
def test_codec_storage_failure_is_platform_artifact_integrity(
    monkeypatch,
    failure_at: str,
) -> None:
    from webarchiver.site_ai import execution_assertions

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    payload = b"<main>valid</main>"
    artifact = _artifact(
        artifact_id=81,
        file_id=12,
        offset=0,
        payload=payload,
    )
    storage = MagicMock()
    factory = MagicMock(return_value=storage)
    if failure_at == "factory":
        factory.side_effect = OSError("storage offline")
    else:
        storage.get_bytes.side_effect = FileNotFoundError("pack missing")
    decoder = MagicMock()
    monkeypatch.setattr(
        execution_assertions,
        "_decode_with_charset_detection",
        decoder,
    )
    try:
        db.add_all([ArtifactFile(id=12, written_bytes=len(payload)), artifact])
        db.commit()

        with pytest.raises(
            SiteAiArtifactIntegrityError,
            match="bytes are unavailable",
        ):
            _decoded_artifact_html(
                db,
                artifact_id=artifact.id,
                content_type="text/html",
                capture_kind="get",
                capture_id=9,
                url="https://example.com/a",
                package=SimpleNamespace(id=3),
                artifact_storage_factory=factory,
                required=True,
            )

        decoder.assert_not_called()
    finally:
        db.close()
        engine.dispose()


@pytest.mark.parametrize(
    "stored",
    [
        b"short",
        b"x" * len(b"<main>valid</main>"),
        bytearray(b"<main>valid</main>"),
    ],
)
def test_codec_integrity_precedes_charset_decode(
    monkeypatch,
    stored: object,
) -> None:
    from webarchiver.site_ai import execution_assertions

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    payload = b"<main>valid</main>"
    artifact = _artifact(
        artifact_id=82,
        file_id=13,
        offset=0,
        payload=payload,
    )
    storage = MagicMock()
    storage.get_bytes.return_value = stored
    decoder = MagicMock()
    monkeypatch.setattr(
        execution_assertions,
        "_decode_with_charset_detection",
        decoder,
    )
    try:
        db.add_all([ArtifactFile(id=13, written_bytes=len(payload)), artifact])
        db.commit()

        with pytest.raises(
            SiteAiArtifactIntegrityError,
            match="failed integrity validation",
        ):
            _decoded_artifact_html(
                db,
                artifact_id=artifact.id,
                content_type="text/html",
                capture_kind="get",
                capture_id=9,
                url="https://example.com/a",
                package=SimpleNamespace(id=3),
                artifact_storage_factory=lambda: storage,
                required=True,
            )

        decoder.assert_not_called()
    finally:
        db.close()
        engine.dispose()
