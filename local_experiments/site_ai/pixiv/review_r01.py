"""Independent, bounded review of r01 using its frozen runtime and submitted tree.

Source changes occur only at HTTP transport boundaries. No candidate edits, live
application writes, or authoring feedback are involved.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
ROUND = ROOT / "local_experiments/site_ai/pixiv/rounds/sol61-max-20261022-r01"
EXTERNAL = ROOT.parent / ".aichiver-site-ai-experiments/pixiv/sol61-max-20261022-r01"
SOURCE = EXTERNAL / "frozen-inputs/source"
CANDIDATE = ROUND / "candidate"
OUTPUT = ROUND / "independent-review"
sys.path.insert(0, str(SOURCE / "src"))


def main():
    OUTPUT.mkdir(exist_ok=True)
    postgres = pwd.getpwnam("postgres")
    temporary = Path(tempfile.mkdtemp(prefix="aichiver-review-r01-"))
    os.chown(temporary, postgres.pw_uid, postgres.pw_gid)
    pg = Path("/usr/lib/postgresql/18/bin")
    def run(*args):
        return subprocess.run(["runuser", "-u", "postgres", "--", *map(str, args)],
                              check=True, capture_output=True, text=True)
    run(pg / "initdb", "-D", temporary / "data", "-A", "trust", "--no-locale", "--encoding=UTF8")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    run(pg / "pg_ctl", "-D", temporary / "data", "-l", temporary / "postgres.log",
        "-o", f"-h 127.0.0.1 -p {port} -k {temporary}", "-w", "start")
    try:
        run(pg / "createdb", "-h", "127.0.0.1", "-p", port, "independent")
        result = evaluate(f"postgresql+psycopg://postgres@127.0.0.1:{port}/independent", temporary)
        (OUTPUT / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n")
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    finally:
        run(pg / "pg_ctl", "-D", temporary / "data", "-m", "fast", "-w", "stop")
        (OUTPUT / "postgres-location.txt").write_text(str(temporary) + "\n")


def evaluate(url, temporary):
    import httpx
    from sqlalchemy import text
    from aichiver.config import Settings, get_settings
    from aichiver.db.schema import create_schema
    from aichiver.db.session import build_session_factory
    from aichiver.db.bootstrap import bootstrap_database
    from aichiver.db.models import SiteAiPackage, ApexDomain
    from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
    from aichiver.packages.layout import default_package_layout
    from aichiver.packages.source.repository import PackageRepository
    from aichiver.packages.source.exports import CommitExportStore
    from aichiver.packages.source.current import CurrentReleaseReader
    from aichiver.packages.factory import build_host_resources, production_environment_factory
    from aichiver.capture.politeness.postgres import PostgresApexThrottle
    from aichiver.packages.runtime import PackageRuntime
    from site_package_sdk import ProcessUrlRequest

    os.environ.update(AICHIVER_DATABASE_URL=url, AICHIVER_DATABASE_OWNER_ROLE="postgres")
    get_settings.cache_clear()
    settings = Settings(_env_file=None, database_url=url, database_owner_role="postgres",
        local_artifact_root=str(temporary / "artifacts"), site_ai_package_store_root=str(temporary / "packages"),
        scripts_root=str(SOURCE / "scripts"), background_crawl_enabled=False, periodic_workers=0, tldextract_offline=True)
    engine, sessions = build_session_factory(url, owner_role="postgres")
    with engine.begin() as connection:
        create_schema(connection)
    storage = LocalArtifactStorage(settings.local_artifact_root, packfile_max_bytes=128 * 1024 * 1024)
    with sessions() as session:
        bootstrap_database(session, storage=storage)
        session.add(SiteAiPackage(id=1))
        session.add(ApexDomain(id=-2147483648, apex_hostname="pixiv.net", site_ai_package_id=1))
        session.add(ApexDomain(id=-2147483647, apex_hostname="pximg.net", site_ai_package_id=1))
        session.commit()
    layout = default_package_layout(settings)
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    work = layout.candidate_workspace(1, 1)
    shutil.copytree(CANDIDATE, work)
    revision = repository.commit_candidate(job_id=1, claim_epoch=1, base_commit=None)
    repository.retain_revision(1, revision)
    exports = CommitExportStore(layout, repository)
    reader = CurrentReleaseReader(layout, exports, sessions)
    snapshot = exports.materialize(package_id=1, commit_oid=revision)
    resources = build_host_resources(session_factory=sessions, layout=layout, settings=settings)
    throttle = PostgresApexThrottle(engine=engine, windows=settings.crawl_apex_rate_limit_windows, lock_timeout_seconds=5)
    def runtime_factory():
        return PackageRuntime(reader.current, environment_factory=production_environment_factory(resources, throttle=throttle))
    runtime = runtime_factory()
    runtime.prepare(snapshot)
    with sessions() as session:
        session.get(SiteAiPackage, 1).current_commit_oid = revision
        session.commit()

    index = json.loads((CANDIDATE / "fixtures/index.json").read_text())
    source_detail = json.loads((CANDIDATE / "fixtures/illust-detail.json").read_text())
    source_pages = json.loads((CANDIDATE / "fixtures/illust-pages.json").read_text())
    calls, overrides = [], {}
    detail_url = "https://www.pixiv.net/ajax/illust/150276221?lang=ja"
    pages_url = "https://www.pixiv.net/ajax/illust/150276221/pages?lang=ja"
    relevant_listing = {"error": False, "body": {"illust": {"total": 1, "lastPage": 1, "data": [
        {k: source_detail["body"][k] for k in ("id", "title", "userId", "userName", "illustType", "pageCount", "createDate")}
    ]}}}
    relevant_listing["body"]["illust"]["data"][0]["tags"] = ["マリア様がみてる"]
    def transport(client, request):
        address = str(request.url)
        calls.append(address)
        if address in overrides:
            body = json.dumps(overrides[address], ensure_ascii=False).encode()
            status, media = 200, "application/json"
        elif request.url.path.startswith("/ajax/search/illustrations/"):
            body = json.dumps(relevant_listing, ensure_ascii=False).encode()
            status, media = 200, "application/json"
        else:
            assert address in index, ("unplanned network", address)
            fixture = index[address]
            body = (CANDIDATE / "fixtures" / fixture["file"]).read_bytes()
            status, media = fixture["status"], fixture["content_type"]
        return httpx.Response(status, headers={"Content-Type": media}, stream=httpx.ByteStream(body), request=request)
    def execute(sql):
        with sessions() as session:
            session.execute(text(sql))
            session.commit()
    def state():
        with sessions() as session:
            return dict(session.execute(text("SELECT availability,summary_digest,complete_version,next_check<=now() AS due,force_refresh,checked_at FROM px1_works WHERE kind='illust' AND work_id=150276221")).mappings().one())
    def invoke(address):
        req = ProcessUrlRequest(url=address, url_id=0, apex_domain_id=-2147483648, apex_hostname="pixiv.net")
        return runtime.call(1, "router", "process_url", {"request": req}, url=address)
    work_url = "https://www.pixiv.net/artworks/150276221"
    report = {"runtime_source": str(SOURCE), "candidate_source": str(CANDIDATE), "candidate_edited": False}
    try:
        with patch.object(httpx.HTTPTransport, "handle_request", transport):
            unrelated = copy.deepcopy(source_detail)
            unrelated["body"]["tags"] = {"tags": [{"tag": "unrelated"}]}
            overrides[detail_url] = unrelated
            report["first_request"] = {"outcome": invoke(work_url).outcome, "state": state()}
            del overrides[detail_url]
            report["relevant_discovery"] = {"outcome": invoke("https://www.pixiv.net/tags/マリア様がみてる/illustrations").outcome, "state": state()}
            # Other scheduled searches are future-dated so this check distinguishes
            # work eligibility from discovery fairness, without fabricating work state.
            execute("UPDATE px1_scans SET due_at=now()+interval '1 day'")
            runtime.close()
            runtime = runtime_factory()
            start = len(calls)
            result = runtime.call(1, "periodic", "collect", {})
            report["after_discovery_periodic"] = {"outcome": result.outcome, "requests": calls[start:], "state": state()}
            runtime.call(1, "frontend", "enqueue", {"payload": {"url": work_url}})
            start = len(calls)
            result = runtime.call(1, "periodic", "collect", {})
            report["after_explicit_enqueue_periodic"] = {"outcome": result.outcome, "requests": calls[start:], "state": state()}
            # A direct external request proves the current source and storage path
            # are usable; it must not be mistaken for successful periodic recovery.
            start = len(calls)
            report["direct_entry_control"] = {"outcome": invoke(work_url).outcome, "requests": calls[start:], "state": state()}
            original = json.loads(runtime.call(1, "frontend", "read", {"path": "work/illust/150276221", "query": {}}).body)
            report["saved_originals"] = []
            for i in range(2):
                rendered = runtime.call(1, "frontend", "read", {"path": f"asset/illust/150276221/{i}", "query": {}})
                data = (CANDIDATE / f"fixtures/illust-image-{i}.bin").read_bytes()
                report["saved_originals"].append({"index": i, "bytes": len(rendered.body), "equal_source": rendered.body == data})
            changed = copy.deepcopy(source_pages)
            changed["body"][0]["width"] += 1
            overrides[pages_url] = changed
            execute("UPDATE px1_works SET next_check=now() WHERE kind='illust' AND work_id=150276221")
            start = len(calls)
            try:
                result = invoke(work_url)
                document = json.loads(runtime.call(1, "frontend", "read", {"path": "work/illust/150276221", "query": {}}).body)
                report["changed_media_contract"] = {"outcome": result.outcome, "requests": calls[start:],
                    "source_width": changed["body"][0]["width"], "stored_width": document["entries"][0].get("width"),
                    "old_version": original["version"], "new_version": document["version"], "state": state()}
            except Exception as error:
                report["changed_media_contract"] = {"rejected": type(error).__name__, "reason": str(error), "requests": calls[start:]}
        report["all_requests"] = calls
        report["periodic_recovery_passed"] = bool(report["after_discovery_periodic"]["state"]["complete_version"])
        report["manual_queue_recovery_passed"] = bool(report["after_explicit_enqueue_periodic"]["state"]["complete_version"])
        return report
    finally:
        runtime.close()
        resources.close()
        engine.dispose()


if __name__ == "__main__":
    main()
