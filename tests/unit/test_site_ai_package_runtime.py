import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.site_ai.package_runtime import (
    SitePackageRuntimeError,
    get_record_by_url,
    package_dir_from_script_path,
    render_url,
)


def _write_package(tmp_path):
    package_dir = tmp_path / "site_packages" / "5"
    package_dir.mkdir(parents=True)
    (package_dir / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "site_ai_apex_package",
                "apex_hostname": "example.com",
                "apex_domain_id": 5,
                "status": "approved",
                "entrypoints": {
                    "router": "router.py",
                    "assertions": "assertions.py",
                },
                "capabilities": ["render_url"],
                "crawlers": [
                    {"script_id": 5, "script": "0.py", "codec": "0.codec.html", "active": True}
                ],
            }
        ),
        encoding="utf-8",
    )
    (package_dir / "router.py").write_text(
        "def route_url(url):\n"
        "    return '0.py'\n",
        encoding="utf-8",
    )
    (package_dir / "0.py").write_text(
        "def get_record_by_url(url):\n"
        "    return [{'record_key': url, 'record_type': 'article', 'source_url': url, 'title': 'Title'}]\n\n"
        "def render_url(url):\n"
        "    return {'html': '<main>Title Body</main>', 'record_keys': [url], 'record_type': 'article'}\n\n",
        encoding="utf-8",
    )
    script_path = package_dir / "0.py"
    return package_dir, script_path


def test_package_runtime_loads_stable_render_interface(tmp_path) -> None:
    package_dir, script_path = _write_package(tmp_path)

    assert package_dir_from_script_path(script_path) == package_dir

    records = get_record_by_url(package_dir, "https://example.com/a")
    rendered = render_url(package_dir, "https://example.com/a")

    assert records[0].record_key == "https://example.com/a"
    assert records[0].fields == {}
    assert rendered.html == "<main>Title Body</main>"
    assert rendered.record_keys == ["https://example.com/a"]


def test_package_runtime_rejects_router_target_missing_from_manifest(tmp_path) -> None:
    package_dir, _script_path = _write_package(tmp_path)
    manifest_path = package_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["crawlers"] = []
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(SitePackageRuntimeError, match="manifest crawler"):
        render_url(package_dir, "https://example.com/a")


def test_package_runtime_rejects_unregistered_manifest_crawler_when_db_is_available(tmp_path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from webarchiver.db.session import Base

    package_dir, _script_path = _write_package(tmp_path)
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, future=True)()
    try:
        with pytest.raises(SitePackageRuntimeError, match="not registered"):
            render_url(package_dir, "https://example.com/a", db=db, stage="production")
    finally:
        db.close()
        engine.dispose()


def test_package_runtime_renders_via_site_script_extractor_entrypoint(tmp_path) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import CrawlerScript, SiteAiRecordView
    from webarchiver.db.session import Base

    package_dir = tmp_path / "site_packages" / "5"
    package_dir.mkdir(parents=True)
    (package_dir / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "site_ai_apex_package",
                "apex_hostname": "example.com",
                "apex_domain_id": 5,
                "status": "approved",
                "package_version": "v1",
                "entrypoints": {
                    "router": "router.py",
                    "assertions": "assertions.py",
                },
                "crawlers": [
                    {"script_id": 5, "script": "0.py", "codec": "0.codec.html", "active": True}
                ],
            }
        ),
        encoding="utf-8",
    )
    (package_dir / "router.py").write_text(
        "def route_url(url):\n"
        "    return '0.py'\n",
        encoding="utf-8",
    )
    (package_dir / "0.py").write_text(
        "from __future__ import annotations\n"
        "from pathlib import Path as _Path\n"
        "from scripts.system.site_script_base import SiteScript\n\n\n"
        "class CrawlerScript(SiteScript):\n"
        "    package_dir = str(_Path(__file__).resolve().parent)\n"
        "    script_provenance_path = str(_Path(__file__).resolve())\n\n\n"
        "_SCRIPT = CrawlerScript()\n"
        "render_url = _SCRIPT.render_url\n"
        "get_record_by_url = _SCRIPT.get_record_by_url\n",
        encoding="utf-8",
    )
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        db.add(
            CrawlerScript(
                id=5,
                script_path=str(package_dir / "0.py"),
                status=ScriptStatus.ACTIVE,
                is_active=True,
            )
        )
        db.add(
            SiteAiRecordView(
                apex_domain_id=5,
                site_package_id=1,
                script_id=None,
                source_url="https://example.com/a",
                record_key="https://example.com/a",
                record_type="article",
                stage="production",
                staging_run_id="",
                record_json={"source_url": "https://example.com/a", "title": "Hello", "body": "World body"},
            )
        )
        db.commit()

        rendered = render_url(package_dir, "https://example.com/a", db=db, stage="production")
        records = get_record_by_url(package_dir, "https://example.com/a", db=db, stage="production")

        assert "Hello" in rendered.html
        assert "World body" in rendered.html
        assert rendered.record_keys == ["https://example.com/a"]
        assert records[0].record_key == "https://example.com/a"
    finally:
        db.close()
        engine.dispose()


def test_package_runtime_render_sees_root_records_but_discards_all_authored_writes(
    tmp_path,
    monkeypatch,
) -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from webarchiver.db.models import (
        ApexDomain,
        Artifact,
        ArtifactFile,
        SiteAiPackage,
        SiteAiRecordView,
    )
    from webarchiver.db.session import Base

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add(ApexDomain(id=1, apex_hostname="example.com"))
        package = SiteAiPackage(
            id=1,
            apex_domain_id=1,
            script_id=None,
            apex_hostname="example.com",
            package_path=str(tmp_path),
            package_version="v1",
            status="approved",
        )
        artifact = Artifact(
            id=1,
            file_id=1,
            offset=7,
            size_bytes=3,
            content_hash="original-hash",
        )
        stored = SiteAiRecordView(
            id=1,
            apex_domain_id=1,
            site_package_id=1,
            script_id=None,
            source_url="https://example.com/stored",
            record_key="stored",
            record_type="article",
            stage="production",
            staging_run_id="",
            record_json={"title": "stored"},
        )
        db.add_all([ArtifactFile(id=1, written_bytes=10), artifact, package, stored])
        db.commit()

        pending = SiteAiRecordView(
            id=2,
            apex_domain_id=1,
            site_package_id=1,
            script_id=None,
            source_url="https://example.com/pending",
            record_key="pending",
            record_type="article",
            stage="production",
            staging_run_id="",
            record_json={"title": "pending"},
        )
        db.add(pending)
        db.flush()
        observed: list[str] = []

        def authored_render(url, *, db=None, stage=None):
            assert stage == "production"
            visible = db.get(SiteAiRecordView, 2)
            assert visible is not None
            observed.append(visible.record_json["title"])

            db.get(SiteAiRecordView, 1).record_json = {"title": "corrupt"}
            db.get(SiteAiRecordView, 1).is_deleted = True
            visible.record_json = {"title": "corrupt pending"}
            db.get(Artifact, 1).offset = 999
            db.get(Artifact, 1).is_deleted = True
            db.get(SiteAiPackage, 1).status = "frozen"
            db.flush()
            db.execute(
                text(
                    "UPDATE site_ai_packages "
                    "SET package_version = 'raw-sql-write' WHERE id = 1"
                )
            )
            return {
                "html": f"<main>{url}</main>",
                "record_keys": ["pending"],
            }

        monkeypatch.setattr(
            "webarchiver.site_ai.package_runtime._load_routed_module",
            lambda *_args, **_kwargs: (
                SimpleNamespace(render_url=authored_render),
                None,
                tmp_path / "0.py",
            ),
        )

        rendered = render_url(
            tmp_path,
            "https://example.com/pending",
            db=db,
            stage="production",
        )

        assert rendered.record_keys == ["pending"]
        assert observed == ["pending"]
        db.expire_all()
        assert db.get(SiteAiRecordView, 1).record_json == {"title": "stored"}
        assert db.get(SiteAiRecordView, 1).is_deleted is False
        assert db.get(SiteAiRecordView, 2).record_json == {"title": "pending"}
        assert db.get(Artifact, 1).offset == 7
        assert db.get(Artifact, 1).is_deleted is False
        assert db.get(SiteAiPackage, 1).status == "approved"
        assert db.get(SiteAiPackage, 1).package_version == "v1"

        db.commit()
        db.expire_all()
        assert db.get(SiteAiRecordView, 2).record_json == {"title": "pending"}
        assert db.get(Artifact, 1).offset == 7
        assert db.get(SiteAiPackage, 1).package_version == "v1"
    engine.dispose()


def test_site_script_capture_artifact_is_always_the_raw_response(tmp_path) -> None:
    from scripts.system.site_script_base import SiteScript
    from webarchiver.capture.base import CaptureResult

    script_path = tmp_path / "site_packages" / "7" / "3.py"
    script_path.parent.mkdir(parents=True)
    script_path.write_text("VALUE = 1\n", encoding="utf-8")

    class NumberedScript(SiteScript):
        script_provenance_path = str(script_path)
        codec_records = True

    html = "<html><body><main><h1>Title</h1><p>Useful body text.</p></main></body></html>"
    payload, content_type, processor_script_id = NumberedScript().artifact_payload(
        script_id=99,
        url="https://example.com/a",
        capture_result=CaptureResult(
            request_url="https://example.com/a",
            final_url="https://example.com/a",
            status_code=200,
            content_type="text/html",
            raw_bytes=html.encode("utf-8"),
            html=html,
        ),
    )

    assert payload == html.encode("utf-8")
    assert content_type == "text/html"
    assert processor_script_id == 0


def test_script_execution_renders_site_ai_url_from_apex_package(tmp_path) -> None:
    _package_dir, script_path = _write_package(tmp_path)
    apex = SimpleNamespace(apex_hostname="example.com", route_script_id=7)
    script = SimpleNamespace(id=7, script_path=str(script_path))
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [apex_query, script_query]

    service = ScriptExecutionService(extract_apex_domain_fn=lambda _url: "example.com")
    rendered = service.render_site_ai_url(db, url="https://example.com/a")

    assert rendered.html == "<main>Title Body</main>"
    assert rendered.record_keys == ["https://example.com/a"]
