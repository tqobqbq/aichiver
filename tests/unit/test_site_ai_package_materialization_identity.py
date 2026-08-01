from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    CrawlPlan,
    CrawlerScript,
    SiteAiPackage,
    SiteAiRecordView,
    SiteAiTrialRun,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.contracts import SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.historical_acceptance import assert_historical_acceptance
from webarchiver.site_ai.package_lineage import load_package_manifest
from webarchiver.site_ai.package_materialization import (
    prepare_site_package,
    publish_prepared_site_package,
)
from webarchiver.site_ai.package_paths import site_package_dir
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


_NO_ACTIVE_CRAWL = {
    "worthwhile": False,
    "reason": "no evidence-backed periodic discovery value",
}


@pytest.fixture
def database(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'identity.sqlite'}",
        future=True,
        isolation_level=None,
    )
    event.listen(
        engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    event.listen(engine, "begin", lambda connection: connection.exec_driver_sql("BEGIN"))
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _author(root: Path, *stems: str) -> dict[str, object]:
    root.mkdir(parents=True)
    template = Template(
        parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
        page_type="article",
    )
    for stem in stems:
        (root / f"{stem}.py").write_text(
            "def capture_url(**kwargs):\n    return {'capture_kind': 'get'}\n",
            encoding="utf-8",
        )
        (root / f"{stem}.codec.html").write_text(
            to_codec_html(template),
            encoding="utf-8",
        )
    (root / "router.py").write_text(
        f"def route_url(url):\n    return {f'{stems[0]}.py'!r}\n",
        encoding="utf-8",
    )
    return {
        "scripts": [str(root / f"{stem}.py") for stem in stems],
        "codecs": [str(root / f"{stem}.codec.html") for stem in stems],
        "router": str(root / "router.py"),
        "samples": {
            f"{stem}.codec.html": ["<main><h1>Title</h1></main>"]
            for stem in stems
        },
    }


def _prepare(
    tmp_path: Path,
    authored: dict[str, object],
    *,
    script_id: int,
    apex_domain_id: int,
    target_script_id: int | None = None,
    token: str = "one",
    supersedes: dict[str, int] | None = None,
):
    return prepare_site_package(
        active_crawl=_NO_ACTIVE_CRAWL,
        script_id=script_id,
        target_script_id=target_script_id,
        scripts=authored["scripts"],
        codecs=authored["codecs"],
        router_path=authored["router"],
        apex_hostname="example.com",
        apex_domain_id=apex_domain_id,
        staging_root=tmp_path / f".{token}.prepared",
        final_root=tmp_path / f"{token}.review",
        round_trip_samples_by_codec=authored["samples"],
        crawler_supersedes=supersedes,
    )


def _initial_rows(db: Session, script_path: str) -> tuple[ApexDomain, CrawlerScript]:
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    script = CrawlerScript(
        script_path=script_path,
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db.add_all([apex, script])
    db.commit()
    return apex, script


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda row: setattr(row, "script_path", "/tmp/rebound.py"), "reservation changed"),
        (lambda row: setattr(row, "status", ScriptStatus.ACTIVE), "reservation changed"),
        (lambda row: setattr(row, "is_active", True), "reservation changed"),
    ],
)
def test_primary_reservation_cas_rejects_changed_row(
    database,
    tmp_path,
    mutation,
    message,
) -> None:
    authored = _author(tmp_path / "draft", "0")
    with database() as db:
        apex, script = _initial_rows(db, authored["scripts"][0])
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=script.id,
            apex_domain_id=apex.id,
        )
        mutation(script)
        db.commit()

        with pytest.raises(SitePackageError, match=message):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_secondary_identity_requires_absence(database, tmp_path) -> None:
    authored = _author(tmp_path / "draft", "0", "1")
    with database() as db:
        apex, primary = _initial_rows(db, authored["scripts"][0])
        db.add(
            CrawlerScript(
                script_path=authored["scripts"][1],
                status=ScriptStatus.TRIAL,
                is_active=False,
            )
        )
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
        )

        with pytest.raises(SitePackageError, match="secondary crawler draft path"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_primary_reservation_rejects_existing_package_ownership(database, tmp_path) -> None:
    authored = _author(tmp_path / "draft", "0")
    with database() as db:
        apex, primary = _initial_rows(db, authored["scripts"][0])
        db.add(
            SiteAiPackage(
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                script_id=primary.id,
                package_path=str(tmp_path / "other-package"),
                status="staging",
            )
        )
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
        )

        with pytest.raises(SitePackageError, match="already in use"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_primary_reservation_allows_trial_and_history_evidence(database, tmp_path) -> None:
    authored = _author(tmp_path / "draft", "0")
    with database() as db:
        apex, primary = _initial_rows(db, authored["scripts"][0])
        evidence_package = SiteAiPackage(
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            script_id=None,
            package_path=str(tmp_path / "retired-evidence"),
            status="refused",
        )
        db.add(evidence_package)
        db.flush()
        db.add_all(
            [
                SiteAiTrialRun(
                    site_package_id=evidence_package.id,
                    apex_domain_id=apex.id,
                    script_id=primary.id,
                    staging_run_id="historical-trial",
                ),
                SiteAiRecordView(
                    apex_domain_id=apex.id,
                    site_package_id=evidence_package.id,
                    script_id=primary.id,
                    source_url="https://example.com/history",
                    record_key="history",
                    record_type="article",
                    stage="production",
                    staging_run_id="",
                    record_json={"source_url": "https://example.com/history"},
                ),
            ]
        )
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
        )

        result = publish_prepared_site_package(db, prepared)

        assert result["script_id"] == primary.id
        assert primary.script_path == str(prepared.final_package_dir / "0.py")


@pytest.mark.parametrize("field", ["apex_hostname", "is_deleted"])
def test_initial_publication_revalidates_apex_without_predecessor(
    database,
    tmp_path,
    field,
) -> None:
    authored = _author(tmp_path / "draft", "0")
    with database() as db:
        apex, primary = _initial_rows(db, authored["scripts"][0])
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
        )
        setattr(apex, field, "other.example" if field == "apex_hostname" else True)
        db.commit()

        with pytest.raises(SitePackageError, match="apex identity is not current"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_primary_reservation_rejects_crawl_plan_ownership(database, tmp_path) -> None:
    authored = _author(tmp_path / "draft", "0")
    with database() as db:
        apex, primary = _initial_rows(db, authored["scripts"][0])
        db.add(
            CrawlPlan(
                route_script_id=primary.id,
                entrypoint="plans.py:incremental",
                next_run_at=datetime.now(UTC),
            )
        )
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
        )

        with pytest.raises(SitePackageError, match="already in use"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_missing_secondary_is_created_with_manifest_identity(database, tmp_path) -> None:
    authored = _author(tmp_path / "draft", "0", "1")
    with database() as db:
        apex, primary = _initial_rows(db, authored["scripts"][0])
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
        )

        result = publish_prepared_site_package(db, prepared)
        manifest = load_package_manifest(prepared.final_package_dir)
        secondary = db.query(CrawlerScript).filter(
            CrawlerScript.script_path == result["route_scripts"][1]["script_path"]
        ).one()

        assert manifest.crawlers[1].script_id == secondary.id
        assert secondary.status == ScriptStatus.TRIAL
        assert secondary.is_active is False


def test_second_prepared_publication_cannot_rebind_primary(database, tmp_path) -> None:
    authored = _author(tmp_path / "draft", "0")
    with database() as setup:
        apex, primary = _initial_rows(setup, authored["scripts"][0])
        first = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            apex_domain_id=apex.id,
            token="first",
        )
        second = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            target_script_id=primary.id + 100,
            apex_domain_id=apex.id,
            token="second",
        )

    with database() as stale:
        stale.get(CrawlerScript, primary.id)
        stale.commit()
        with database() as winner:
            publish_prepared_site_package(winner, first)
            winner.commit()
        with pytest.raises(SitePackageError, match="reservation changed"):
            publish_prepared_site_package(stale, second)

    with database() as verify:
        row = verify.get(CrawlerScript, primary.id)
        assert row.script_path == str(first.final_package_dir / "0.py")
        assert not second.final_package_dir.exists()


def _deployed_predecessor(
    db: Session,
    tmp_path: Path,
    monkeypatch,
    *,
    status: str = "frozen",
) -> tuple[ApexDomain, CrawlerScript, SiteAiPackage]:
    scripts_root = tmp_path / "scripts-root"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    old = CrawlerScript(
        script_path=str(tmp_path / "pending.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    db.add_all([apex, old])
    db.flush()
    apex.route_script_id = old.id
    package_dir = site_package_dir(old.id)
    package_dir.mkdir(parents=True)
    old.script_path = str(package_dir / "0.py")
    (package_dir / "0.py").write_text("# deployed\n", encoding="utf-8")
    (package_dir / "0.codec.html").write_text("<main></main>\n", encoding="utf-8")
    (package_dir / "router.py").write_text(
        "def route_url(url):\n    return '0.py'\n",
        encoding="utf-8",
    )
    manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=old.id,
        crawlers=[
            {"script_id": old.id, "script": "0.py", "codec": "0.codec.html"}
        ],
    )
    payload = manifest.model_dump(mode="json", exclude_none=True)
    (package_dir / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        script_id=old.id,
        package_path=str(package_dir),
        status=status,
        manifest_json=payload,
    )
    db.add(package)
    db.commit()
    return apex, old, package


@pytest.mark.parametrize("explicit", [True, False])
def test_supersedes_is_proved_against_frozen_predecessor(
    database,
    tmp_path,
    monkeypatch,
    explicit,
) -> None:
    with database() as db:
        apex, old, _package = _deployed_predecessor(db, tmp_path, monkeypatch)
        authored = _author(tmp_path / "rewrite-draft", "1")
        primary = CrawlerScript(
            script_path=authored["scripts"][0],
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        db.add(primary)
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            target_script_id=old.id,
            apex_domain_id=apex.id,
            token="rewrite",
            supersedes={"1": old.id} if explicit else None,
        )

        publish_prepared_site_package(db, prepared)

        assert load_package_manifest(prepared.final_package_dir).crawlers[0].supersedes == old.id


def test_nonexistent_supersedes_fails_before_file_publication(
    database,
    tmp_path,
    monkeypatch,
) -> None:
    with database() as db:
        apex, old, _package = _deployed_predecessor(db, tmp_path, monkeypatch)
        authored = _author(tmp_path / "rewrite-draft", "1")
        primary = CrawlerScript(
            script_path=authored["scripts"][0],
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        db.add(primary)
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            target_script_id=old.id,
            apex_domain_id=apex.id,
            token="rewrite",
            supersedes={"1": old.id + 999},
        )

        with pytest.raises(SitePackageError, match="active deployed predecessor"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_inactive_predecessor_crawler_cannot_be_superseded(
    database,
    tmp_path,
    monkeypatch,
) -> None:
    with database() as db:
        apex, old, package = _deployed_predecessor(db, tmp_path, monkeypatch)
        package_dir = Path(package.package_path)
        inactive = CrawlerScript(
            script_path=str(package_dir / "8.py"),
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
        db.add(inactive)
        db.flush()
        (package_dir / "8.py").write_text("# inactive lineage\n", encoding="utf-8")
        (package_dir / "8.codec.html").write_text("<main></main>\n", encoding="utf-8")
        payload = dict(package.manifest_json)
        payload["crawlers"] = [
            *payload["crawlers"],
            {
                "script_id": inactive.id,
                "script": "8.py",
                "codec": "8.codec.html",
                "active": False,
            },
        ]
        package.manifest_json = payload
        (package_dir / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
        authored = _author(tmp_path / "rewrite-draft", "1")
        primary = CrawlerScript(
            script_path=authored["scripts"][0],
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        db.add(primary)
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            target_script_id=old.id,
            apex_domain_id=apex.id,
            token="rewrite",
            supersedes={"1": inactive.id},
        )

        with pytest.raises(SitePackageError, match="active deployed predecessor"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def test_cross_apex_crawler_cannot_be_superseded(
    database,
    tmp_path,
    monkeypatch,
) -> None:
    with database() as db:
        apex, old, _package = _deployed_predecessor(db, tmp_path, monkeypatch)
        other_apex = ApexDomain(apex_hostname="other.example", route_script_id=0)
        other = CrawlerScript(
            script_path=str(tmp_path / "other.py"),
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
        db.add_all([other_apex, other])
        db.flush()
        other_apex.route_script_id = other.id
        other_manifest = SiteAiPackageManifest(
            apex_hostname=other_apex.apex_hostname,
            apex_domain_id=other_apex.id,
            script_id=other.id,
            crawlers=[
                {"script_id": other.id, "script": "0.py", "codec": "0.codec.html"}
            ],
        ).model_dump(mode="json", exclude_none=True)
        db.add(
            SiteAiPackage(
                apex_domain_id=other_apex.id,
                apex_hostname=other_apex.apex_hostname,
                script_id=other.id,
                package_path=str(tmp_path / "other-package"),
                status="approved",
                manifest_json=other_manifest,
            )
        )
        authored = _author(tmp_path / "rewrite-draft", "1")
        primary = CrawlerScript(
            script_path=authored["scripts"][0],
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        db.add(primary)
        db.commit()
        prepared = _prepare(
            tmp_path,
            authored,
            script_id=primary.id,
            target_script_id=old.id,
            apex_domain_id=apex.id,
            token="rewrite",
            supersedes={"1": other.id},
        )

        with pytest.raises(SitePackageError, match="active deployed predecessor"):
            publish_prepared_site_package(db, prepared)

        assert not prepared.final_package_dir.exists()


def _candidate(
    db: Session,
    tmp_path: Path,
    *,
    apex: ApexDomain,
    old: CrawlerScript,
    supersedes: int,
) -> SiteAiPackage:
    package_dir = tmp_path / "candidate"
    package_dir.mkdir()
    new = CrawlerScript(
        script_path=str(package_dir / "1.py"),
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db.add(new)
    db.flush()
    manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=old.id,
        crawlers=[
            {
                "script_id": new.id,
                "script": "1.py",
                "codec": "1.codec.html",
                "supersedes": supersedes,
            }
        ],
    )
    payload = manifest.model_dump(mode="json", exclude_none=True)
    (package_dir / "manifest.json").write_text(json.dumps(payload), encoding="utf-8")
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        script_id=old.id,
        package_path=str(package_dir),
        status="candidate",
        manifest_json=payload,
    )
    db.add(package)
    db.flush()
    return package


def test_historical_gate_reproves_refused_rewrite_predecessor_with_empty_history(
    database,
    tmp_path,
    monkeypatch,
) -> None:
    with database() as db:
        apex, old, predecessor = _deployed_predecessor(
            db,
            tmp_path,
            monkeypatch,
        )
        candidate = _candidate(db, tmp_path, apex=apex, old=old, supersedes=old.id)
        predecessor.status = "refused"
        predecessor.review_note = f"rewritten by site AI package {candidate.id}"
        db.commit()

        assert_historical_acceptance(db, package=candidate)


def test_historical_gate_rejects_stale_supersedes_even_with_empty_history(
    database,
    tmp_path,
    monkeypatch,
) -> None:
    with database() as db:
        apex, old, _predecessor = _deployed_predecessor(
            db,
            tmp_path,
            monkeypatch,
        )
        candidate = _candidate(
            db,
            tmp_path,
            apex=apex,
            old=old,
            supersedes=old.id + 999,
        )
        db.commit()

        with pytest.raises(SiteAiAssertionError, match="lineage proof failed"):
            assert_historical_acceptance(db, package=candidate)


def test_historical_gate_ignores_unrelated_refused_generation_without_predecessor(
    database,
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path / "scripts-root",
    )
    with database() as db:
        apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
        candidate_dir = tmp_path / "candidate"
        candidate_dir.mkdir()
        script = CrawlerScript(
            script_path=str(candidate_dir / "0.py"),
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        db.add_all([apex, script])
        db.flush()
        manifest = SiteAiPackageManifest(
            apex_hostname=apex.apex_hostname,
            apex_domain_id=apex.id,
            script_id=script.id,
            crawlers=[
                {
                    "script_id": script.id,
                    "script": "0.py",
                    "codec": "0.codec.html",
                }
            ],
        )
        payload = manifest.model_dump(mode="json", exclude_none=True)
        (candidate_dir / "manifest.json").write_text(
            json.dumps(payload),
            encoding="utf-8",
        )
        candidate = SiteAiPackage(
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            script_id=script.id,
            package_path=str(candidate_dir),
            status="candidate",
            manifest_json=payload,
        )
        unrelated = SiteAiPackage(
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            script_id=None,
            package_path=str(tmp_path / "refused-generation"),
            status="refused",
            review_note="generation was refused before materialization",
        )
        db.add_all([candidate, unrelated])
        db.commit()

        assert_historical_acceptance(db, package=candidate)
