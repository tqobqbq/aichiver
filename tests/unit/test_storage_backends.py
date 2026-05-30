from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import ArtifactFile
from webarchiver.storage.local_backend import LocalArtifactStorage, packfile_storage_key, parse_packfile_storage_key


def _session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    ArtifactFile.__table__.create(engine)
    return sessionmaker(bind=engine, future=True)


def test_local_artifact_storage_appends_and_reads_packfile_bytes(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1024)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"alpha", db=db, content_hash="a" * 32)
        second = storage.put_bytes(b"beta", db=db, content_hash="b" * 32)
        db.commit()

    assert first.storage_key == "artifact-pack://1/0/5"
    assert second.storage_key == "artifact-pack://1/5/4"
    assert storage.get_bytes(first.storage_key) == b"alpha"
    assert storage.get_bytes(second.storage_key) == b"beta"


def test_local_artifact_storage_creates_new_packfile_when_append_would_exceed_limit(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=8)
    factory = _session_factory()

    with factory() as db:
        first = storage.put_bytes(b"12345", db=db)
        second = storage.put_bytes(b"6789", db=db)
        third = storage.put_bytes(b"x", db=db)
        db.commit()

    assert first.storage_key == "artifact-pack://1/0/5"
    assert second.storage_key == "artifact-pack://1/5/4"
    assert third.storage_key == "artifact-pack://2/0/1"
    assert storage.get_bytes(second.storage_key) == b"6789"


def test_local_artifact_storage_allows_single_payload_to_exceed_packfile_limit(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=4)
    factory = _session_factory()

    with factory() as db:
        stored = storage.put_bytes(b"larger", db=db)
        followup = storage.put_bytes(b"ok", db=db)
        db.commit()

    assert stored.storage_key == "artifact-pack://1/0/6"
    assert followup.storage_key == "artifact-pack://2/0/2"
    assert storage.get_bytes(stored.storage_key) == b"larger"


def test_local_artifact_storage_lists_packfiles_with_cursor(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=1)
    factory = _session_factory()

    with factory() as db:
        storage.put_bytes(b"a", db=db)
        storage.put_bytes(b"b", db=db)
        storage.put_bytes(b"c", db=db)
        db.commit()

    first = storage.list_keys_page(limit=2)
    second = storage.list_keys_page(limit=2, cursor=first["next_cursor"])

    assert first["has_more"] is True
    assert len(first["keys"]) == 2
    assert second["has_more"] is False
    assert len(second["keys"]) == 1


def test_packfile_storage_key_parser_round_trips() -> None:
    key = packfile_storage_key(file_id=12, offset=34, size_bytes=56)
    parsed = parse_packfile_storage_key(key)

    assert key == "artifact-pack://12/34/56"
    assert parsed.file_id == 12
    assert parsed.offset == 34
    assert parsed.size_bytes == 56


def test_local_artifact_storage_backend_capability_profile_describes_packfiles(tmp_path) -> None:
    storage = LocalArtifactStorage(str(tmp_path), packfile_max_bytes=99)

    profile = storage.backend_capability_profile()

    assert profile["backend"] == "local-packfile"
    assert profile["content_addressed_put"]["hash_algorithm"] == "xxh3-128"
    assert profile["packfile"] == {
        "max_bytes": 99,
        "single_writer_per_file": True,
        "storage_key_format": "artifact-pack://{file_id}/{offset}/{size_bytes}",
    }
