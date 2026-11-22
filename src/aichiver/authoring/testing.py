"""Disposable production-runtime checks for package authors, outside lifecycle trial.

This module is a host-side authoring tool, never a generated package dependency.
It owns a temporary local PostgreSQL cluster, repository, artifacts and resources.
It runs real SDK stages and serves the production frontend routes without starting
the crawler, authoring workflow or other background jobs.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import pwd
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from site_package_sdk import ProcessUrlRequest, ProcessUrlResult


def frontend_diagnostics(candidate: Path | None = None) -> list[dict[str, object]]:
    """Report HTML parser repairs in the registered static frontend, without a server.

    Defaults to AICHIVER_CANDIDATE_ROOT. Each diagnostic identifies the package-relative
    file, line, column and parser code. The candidate tool includes nonempty diagnostics
    after successful structure/lifecycle checks. Inspect their effect in the browser;
    parser recovery is not a browser-behavior verdict, and newer HTML constructs may
    exceed this parser's vocabulary. Dynamic markup and control behavior still need
    actual consumer checks. Missing doctypes are omitted so fragments remain usable.
    No candidate imports, writes, database or network operations occur.
    """
    import html5lib
    from aichiver.packages.contract import read_frontend_registration

    root = Path(candidate or os.environ['AICHIVER_CANDIDATE_ROOT']).resolve()
    registration = read_frontend_registration(root)
    if registration is None:
        return []
    diagnostics = []
    for path in sorted((root / registration.static_root).rglob('*.html')):
        parser = html5lib.HTMLParser()
        parser.parse(path.read_text(encoding='utf-8'), scripting=True)
        for (line, column), code, details in parser.errors:
            if code.startswith('expected-doctype-'):
                continue
            diagnostics.append({'file': str(path.relative_to(root)), 'line': line,
                                'column': column, 'code': code, 'details': details})
    return diagnostics


class Sandbox:
    """One immutable candidate, with committed data shared by successive calls."""

    def __init__(self, *, settings, sessions, layout, reader, snapshot, resources, throttle):
        self.settings, self.sessions, self.layout = settings, sessions, layout
        self.reader, self.snapshot = reader, snapshot
        self.resources, self.throttle = resources, throttle
        self.package_id = snapshot.package_id
        self.runtime = None
        self.restart()

    def restart(self) -> None:
        """Replace the resident Runtime; retain committed SQL, artifacts and files.

        Does not rerun prepare. Finish any frontend() context before restarting.
        """
        from aichiver.packages.factory import production_environment_factory
        from aichiver.packages.runtime import PackageRuntime

        if self.runtime is not None:
            self.runtime.close()
        self.runtime = PackageRuntime(self.reader.current,
            environment_factory=production_environment_factory(self.resources, throttle=self.throttle))

    def call(self, module: str, function: str, kwargs: dict | None = None, *, url: str | None = None):
        """Call a fixed production entry, e.g. frontend.ACTION or periodic.PLAN.

        SDK stages commit normally except lifecycle validation. Exceptions propagate,
        and earlier committed stages survive.
        For module='lifecycle', use function='validate' to run prepare() then trial(),
        or function='prepare' for prepare() alone; there is no 'trial' dispatch name.
        test.call('lifecycle', 'validate') uses the same business-SQL rollback as the
        candidate CLI's --validate; files, network and quota effects remain independent.
        test.call('lifecycle', 'prepare') commits prepare's business SQL.
        For module='router', function is the selected site operation from --api site
        (e.g. 'render'), with that operation's kwargs and url=URL. The Runtime calls
        router.select itself; do not call the selector or wrap the kwargs again.
        This dispatches the entry directly; it does not test scheduler selection or
        the host's automatic pause/LLM diagnosis workflow.
        """
        if module == "lifecycle" and function not in {"prepare", "validate"}:
            raise ValueError("lifecycle dispatch is 'prepare' or 'validate' (prepare then trial)")
        return self.runtime.call(self.package_id, module, function, kwargs or {}, url=url)

    def process(self, request: ProcessUrlRequest) -> ProcessUrlResult:
        """Invoke router.select -> process_url for the exact supplied request.

        Reuse this same request after deferred, including its refresh intent. HTTP
        and quotas are real unless the author replaces an external I/O boundary.
        """
        return self.call("router", "process_url", {"request": request}, url=request.url)

    def sql(self, statement: str, parameters: dict | None = None) -> list[dict]:
        """Execute and commit SQL in this disposable database; return mapped rows.

        Use for independent readback, schema inspection and explicit test-state setup.
        Empty list for statements without rows. This is not the application database.
        Inspect unfamiliar tables through information_schema before naming their columns.
        Platform columns may encode domain values; artifacts() and defer_http() avoid
        interpreting their internal size/time representations in authoring tests.
        """
        from sqlalchemy import text

        with self.sessions() as session:
            result = session.execute(text(statement), parameters or {})
            rows = [dict(row) for row in result.mappings()] if result.returns_rows else []
            session.commit()
            return rows

    def artifacts(self) -> list[dict[str, int]]:
        """Return artifact_id and decoded size_bytes for each retained payload.

        Includes the bootstrap empty artifact. Match IDs from business rows or failure
        receipts to these records; size_bytes is a domain value, not a SQL column.
        This reads only the disposable database and does not read the payload files.
        """
        from sqlalchemy import select
        from aichiver.db.models import Artifact

        with self.sessions() as session:
            return [{"artifact_id": item.id, "size_bytes": item.size_bytes}
                    for item in session.scalars(select(Artifact).order_by(Artifact.id))]

    @contextmanager
    def defer_http(self, apex_hostname: str, *, seconds: int = 60) -> Iterator[None]:
        """Temporarily exhaust one apex's configured HTTP quotas in this sandbox.

        Use with test.defer_http('example.com'): around process()/restart() calls.
        Calls inside the context encounter the real SDK RateLimitDeferred before
        transport; use them to check the same public request, including restart().
        On exit, restore the previous quota windows, then retry that same request.
        Other committed data survives. This changes only disposable quota data, not
        application data or the candidate. Keep the quota policy unchanged while
        this context is open; restored quotas can still impose their normal limits.
        seconds is a positive integer; it controls this test condition, not call time.
        """
        from datetime import datetime, timedelta, timezone
        from sqlalchemy import delete, select
        from aichiver.db.apex_identity import intern_apex_ids
        from aichiver.db.models import ApexRateLimitPolicy, ApexRateLimitWindow

        if type(seconds) is not int or seconds <= 0:
            raise ValueError("seconds must be a positive integer")
        window = ApexRateLimitWindow
        with self.sessions() as session:
            apex_id = intern_apex_ids(session, [apex_hostname])[apex_hostname]
            scope = window.apex_domain_id == apex_id
            previous = list(session.execute(select(window.duration_seconds,
                window.window_ends_at, window.used_cost).where(scope)))
            policy = session.get(ApexRateLimitPolicy, apex_id)
            limits = self.throttle.windows if policy is None else policy.windows
            session.execute(delete(window).where(scope))
            until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
            session.add_all(window(apex_domain_id=apex_id, duration_seconds=duration,
                window_ends_at=until, used_cost=capacity) for duration, capacity in limits)
            session.commit()
        try:
            yield
        finally:
            with self.sessions() as session:
                session.execute(delete(window).where(scope))
                session.add_all(window(apex_domain_id=apex_id, duration_seconds=duration,
                    window_ends_at=ends_at, used_cost=used) for duration, ends_at, used in previous)
                session.commit()

    def storage_stats(self) -> dict[str, int]:
        """Measure retained Artifact payloads and physical files in this sandbox.

        artifact_bytes is logical unique payload length; packfile_bytes is physical
        packfile length (including the empty sentinel and any uncommitted tail).
        resource_bytes counts package-owned persistent files. Business SQL payloads
        need their own queries; these counts do not measure database disk allocation.
        """
        artifacts = self.artifacts()
        return {
            "artifact_count": len(artifacts),
            "artifact_bytes": sum(item["size_bytes"] for item in artifacts),
            "packfile_bytes": sum(p.stat().st_size for p in
                                  Path(self.settings.local_artifact_root).rglob("*.pack")),
            "resource_bytes": sum(p.stat().st_size for p in
                                  self.layout.package_resources(self.package_id).rglob("*") if p.is_file()),
        }

    @contextmanager
    def frontend(self, *, base_path: str | None = None, host: str = "::") -> Iterator[str]:
        """Serve the materialized candidate through real frontend HTTP routes.

        Yields its localhost URL for Playwright or an HTTP client. Publication base
        replacement, CSP, revision checks, reads and actions are the production ones.
        The registration URL redirects to the published revision. HTTP clients must
        follow redirects; resolve relative reads/assets from the final response URL.
        Use Playwright locator assertions to await observable result changes after
        actions; the production CSP forbids eval-based waits.
        No crawler runs: queued work needs process() or call('periodic', PLAN).
        This preview does not accept an authoring job or publish to the application.
        """
        import uvicorn
        from aichiver.infra.http_server import bound_http_socket
        from aichiver.api.app import create_app
        from aichiver.config import get_settings
        from aichiver.db.models import SiteAiPackage
        from aichiver.packages.contract import read_frontend_registration
        from aichiver.packages.frontend.service import FrontendRuntime
        from aichiver.packages.frontend.storage import FrontendReleaseStorage

        registration = read_frontend_registration(self.snapshot.source)
        if registration is None:
            raise ValueError("candidate has no frontend.json")
        port = _free_port()
        origin = f"http://127.0.0.1:{port}"
        settings = self.settings.model_copy(update={"app_origin": origin})
        with self.sessions() as session:
            session.get(SiteAiPackage, self.package_id).frontend_registered_name = registration.name
            session.commit()
        # A copied published tree can use the same revision with a different browser base.
        storage = FrontendReleaseStorage(self.layout.frontend_releases if base_path is None
                                         else self.layout.state_root / "review-frontend")
        storage.materialize(package_id=self.package_id, source_root=self.snapshot.source,
                            registration=registration, package_revision=self.snapshot.revision, base_path=base_path)
        frontend = FrontendRuntime(package_zero=self.reader.package_zero(), storage=storage)
        app = create_app(settings=settings)
        app.state.resources = SimpleNamespace(
            session_factory=self.sessions, frontend_runtime=frontend, package_runtime=self.runtime,
        )
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
        with bound_http_socket(host, port) as listener, patch.dict(os.environ, {"AICHIVER_APP_ORIGIN": origin}):
            thread = threading.Thread(target=server.run, kwargs={"sockets": None if listener is None else [listener]}, daemon=True)
            get_settings.cache_clear()
            thread.start()
            try:
                started = time.monotonic()
                while not server.started:
                    if not thread.is_alive() or time.monotonic() - started > 10:
                        raise RuntimeError("disposable frontend failed to start")
                    time.sleep(.02)
                yield origin + f"/frontend/{registration.name}/"
            finally:
                server.should_exit = True
                thread.join()
                get_settings.cache_clear()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def _postgres(*, root: Path | None = None) -> Iterator[tuple[Path, str]]:
    bindir = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    with ExitStack() as stack:
        root = root or Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aichiver-authoring-test-")))
        prefix = []
        if os.geteuid() == 0:
            user = pwd.getpwnam("postgres")
            os.chown(root, user.pw_uid, user.pw_gid)
            prefix = ["runuser", "-u", "postgres", "--"]

        def run(program, *args):
            result = subprocess.run([*prefix, str(bindir / program), *map(str, args)],
                                    capture_output=True, text=True)
            if result.returncode:
                raise RuntimeError(f"temporary PostgreSQL {program}: {result.stderr or result.stdout}")

        run("initdb", "-D", root / "postgres", "-A", "trust", "--no-locale", "--encoding=UTF8", "-U", "postgres")
        port = _free_port()
        run("pg_ctl", "-D", root / "postgres", "-l", root / "postgres.log",
            "-o", f"-h 127.0.0.1 -p {port} -k {root}", "-w", "start")
        try:
            run("createdb", "-h", "127.0.0.1", "-p", port, "-U", "postgres", "authoring_test")
            yield root, f"postgresql+psycopg://postgres@127.0.0.1:{port}/authoring_test"
        finally:
            run("pg_ctl", "-D", root / "postgres", "-m", "fast", "-w", "stop")


@contextmanager
def sandbox(*, apexes: Mapping[int, str], candidate: str | Path | None = None,
            package_id: int | None = None, seed_settings=None, trial: bool = False,
            candidate_commit_oid: str | None = None,
            snapshot_path: Path | None = None, data_root: Path | None = None,
            retain_snapshot: bool = False, resume: bool = False,
            deadline_monotonic: float | None = None) -> Iterator[Sandbox]:
    """Prepare a clean disposable deployment of the current candidate.

    Run from a standalone evidence script. Requires local PostgreSQL server tools
    (pg_config/initdb/pg_ctl); root execution uses the system postgres account.
    candidate/package_id default to AICHIVER_CANDIDATE_ROOT/AICHIVER_TARGET_PACKAGE_ID.
    apexes maps the test request apex IDs to their hostnames, including media apexes.
    The database contains platform bootstrap rows and these apexes, not application
    captures, accounts or learned state. prepare runs once; trial does not run.
    All temporary resources are removed on context exit. Save observations separately
    in AICHIVER_EVIDENCE_DIR. Edit the candidate only between sandbox contexts.

    Operator review supplies seed_settings and candidate_commit_oid to use the
    submitted Git revision in an atomic writable Btrfs snapshot. trial=True
    retains prepare + trial data in that branch. This
    runs in a dedicated worker process; its settings never replace the server's.
    data_root is a host test fixture's already-created empty subvolume; its caller
    owns cleanup. snapshot_path is the host's persisted review branch identity.
    retain_snapshot preserves that branch on exit. resume opens its already-validated
    revision without any source import, apex rebinding, prepare or trial execution.
    """
    from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
    from aichiver.config import Settings, get_settings
    from aichiver.db.bootstrap import bootstrap_database
    from aichiver.authoring.state import STATE_CANCELLED, UNFINISHED_JOB_STATES
    from aichiver.db.models import ApexDomain, SiteAiPackage, AuthoringWorkflow
    from sqlalchemy import update
    from aichiver.db.schema import create_schema
    from aichiver.db.session import build_session_factory
    from aichiver.packages.factory import build_apex_throttle, build_host_resources
    from aichiver.packages.layout import default_package_layout
    from aichiver.packages.source.current import CurrentReleaseReader
    from aichiver.packages.source.exports import CommitExportStore
    from aichiver.packages.source.repository import PackageRepository

    package_id = int(os.environ["AICHIVER_TARGET_PACKAGE_ID"]) if package_id is None else package_id
    with ExitStack() as stack:
        storage_snapshot = None
        if seed_settings is not None:
            from aichiver.authoring.review_snapshot import open_snapshot, writable_snapshot
            if resume:
                root = snapshot_path
                url = stack.enter_context(open_snapshot(seed_settings, root))
            else:
                root, url, storage_snapshot = stack.enter_context(writable_snapshot(
                    seed_settings, destination=snapshot_path, retain=retain_snapshot))
        else:
            root, url = stack.enter_context(_postgres(root=data_root))
        stack.enter_context(patch.dict(os.environ, {
            "AICHIVER_DATABASE_URL": url, "AICHIVER_DATABASE_OWNER_ROLE": "postgres",
        }))
        get_settings.cache_clear()
        stack.callback(get_settings.cache_clear)
        settings = Settings(_env_file=None, database_url=url, database_owner_role="postgres",
            local_artifact_root=str(root / "artifacts"), site_ai_package_store_root=str(root / "packages"),
            scripts_root=str(Path(__file__).resolve().parents[3] / "scripts"),
            background_crawl_enabled=False, periodic_workers=0, tldextract_offline=True)
        engine, sessions = build_session_factory(url, owner_role="postgres")
        stack.callback(engine.dispose)
        if seed_settings is None:
            with engine.begin() as connection:
                create_schema(connection)
        storage = LocalArtifactStorage(settings.local_artifact_root,
                                       packfile_max_bytes=settings.local_artifact_packfile_max_bytes)
        if not resume:
            with sessions() as session:
                if seed_settings is None:
                    bootstrap_database(session, storage=storage)
                else:
                    # Release the copied package/apex writer claims for preview routing.
                    session.execute(update(AuthoringWorkflow).where(
                        AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES),
                    ).values(state=STATE_CANCELLED, wait_for_apex_id=None))
                if session.get(SiteAiPackage, package_id) is None:
                    session.add(SiteAiPackage(id=package_id))
                for ident, hostname in apexes.items():
                    row = session.get(ApexDomain, ident)
                    if row is None:
                        session.add(ApexDomain(id=ident, apex_hostname=hostname, site_ai_package_id=package_id))
                    else:
                        row.site_ai_package_id = package_id
                session.commit()
        layout = default_package_layout(settings)
        layout.ensure_directories()
        repository = PackageRepository(layout)
        if seed_settings is None:
            repository.ensure()
            candidate = Path(candidate or os.environ["AICHIVER_CANDIDATE_ROOT"]).resolve()
            claim = uuid4().int
            shutil.copytree(candidate, layout.candidate_workspace(0), ignore=shutil.ignore_patterns(".git", "__pycache__"))
            revision = repository.commit_candidate(job_id=0, claim_epoch=claim, base_commit=None)
            repository.retain_revision(package_id, revision)
        else:
            revision = candidate_commit_oid
        exports = CommitExportStore(layout, repository)
        reader = CurrentReleaseReader(layout, exports, sessions)
        snapshot = exports.materialize(package_id=package_id, commit_oid=revision)
        resources = build_host_resources(session_factory=sessions, layout=layout, settings=settings)
        stack.callback(resources.close)
        throttle = build_apex_throttle(engine, settings)
        instance = Sandbox(settings=settings, sessions=sessions, layout=layout, reader=reader,
                           snapshot=snapshot, resources=resources, throttle=throttle)
        instance.storage_snapshot = storage_snapshot
        stack.callback(lambda: instance.runtime.close())
        if not resume:
            if trial:
                instance.initialization_report = instance.runtime.validate(
                    snapshot, retain=True, deadline_monotonic=deadline_monotonic)
            else:
                instance.runtime.prepare(snapshot, deadline_monotonic=deadline_monotonic)
            with sessions() as session:
                package = session.get(SiteAiPackage, package_id)
                package.current_commit_oid = revision
                package.runtime_paused = False
                session.commit()
        yield instance


__all__ = ["sandbox", "Sandbox"]
