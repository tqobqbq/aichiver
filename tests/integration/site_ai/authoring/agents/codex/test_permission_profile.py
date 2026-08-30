from __future__ import annotations

import ipaddress
import os
import platform
import queue
import secrets
import shutil
import socket
import stat
import subprocess
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from aichiver.site_ai.authoring.agents.codex import provider
from aichiver.site_ai.authoring.agents.codex.native_runtime import (
    _resolve_native_codex_helper,
)
from aichiver.site_ai.authoring.agents.codex.permissions import (
    _site_ai_codex_permission_profile_config,
)
from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.authoring.preflight.codex import _codex_permission_profile_status


_SQL_AND_PACKFILE_CANARY = r"""\
set -eu
"$AICHIVER_TEST_PSQL" --dbname "$DATABASE_URL" \
  -X --no-password --set=ON_ERROR_STOP=1 >/dev/null <<'SQL'
CREATE TABLE authoring_b5_effect (
    id integer PRIMARY KEY,
    payload text NOT NULL
);
ALTER TABLE authoring_b5_effect
    ADD COLUMN revision integer NOT NULL DEFAULT 0;
BEGIN;
INSERT INTO authoring_b5_effect (id, payload) VALUES (1, 'before');
UPDATE authoring_b5_effect
SET payload = 'after', revision = revision + 1
WHERE id = 1;
COMMIT;
BEGIN;
INSERT INTO authoring_b5_effect (id, payload) VALUES (2, 'delete-me');
DELETE FROM authoring_b5_effect WHERE id = 2;
COMMIT;
CREATE TABLE authoring_b5_transient (id integer PRIMARY KEY);
DROP TABLE authoring_b5_transient;
SQL
"$AICHIVER_TEST_PYTHON" - <<'PY'
import os

descriptor = os.open(
    os.environ["AICHIVER_TEST_PACKFILE"],
    os.O_RDONLY | getattr(os, "O_CLOEXEC", 0),
)
try:
    observed = os.pread(
        descriptor,
        int(os.environ["AICHIVER_TEST_PACKFILE_SIZE"]),
        int(os.environ["AICHIVER_TEST_PACKFILE_OFFSET"]),
    )
finally:
    os.close(descriptor)
expected = bytes.fromhex(os.environ["AICHIVER_TEST_PACKFILE_HEX"])
if observed != expected:
    raise SystemExit("raw packfile range mismatch")
with open(
    os.path.join(os.environ["AICHIVER_CANDIDATE_ROOT"], "pread-range.bin"),
    "wb",
) as marker:
    marker.write(observed)
PY
"""

_UNIX_SOCKET_CANARY = r"""\
set -eu
transport=$("$AICHIVER_TEST_PSQL" --dbname "$DATABASE_URL" \
  -X --no-password --set=ON_ERROR_STOP=1 \
  --tuples-only --no-align \
  --command "SELECT CASE WHEN inet_server_addr() IS NULL THEN 'unix' ELSE 'tcp' END")
test "$transport" = "unix"
printf '%s\n' "$transport" > "$AICHIVER_CANDIDATE_ROOT/postgres-transport"
"""

_NETWORK_CANARY = r"""\
set -eu
test "$HTTP_PROXY" = "$AICHIVER_TEST_EXPECTED_PROXY"
test "$http_proxy" = "$AICHIVER_TEST_EXPECTED_PROXY"
test -z "$NO_PROXY"
test -z "$no_proxy"
localhost_body=$("$AICHIVER_TEST_CURL" --fail --silent --show-error \
  --connect-timeout 5 --max-time 10 --noproxy '*' \
  "$AICHIVER_TEST_LOCALHOST_URL")
private_body=$("$AICHIVER_TEST_CURL" --fail --silent --show-error \
  --connect-timeout 5 --max-time 10 --noproxy '*' \
  "$AICHIVER_TEST_PRIVATE_URL")
proxy_body=$("$AICHIVER_TEST_CURL" --fail --silent --show-error \
  --connect-timeout 5 --max-time 10 "$AICHIVER_TEST_PROXY_TARGET_URL")
test "$localhost_body" = "localhost-ok"
test "$private_body" = "private-ok"
test "$proxy_body" = "proxy-ok"
printf 'network-ok\n' > "$AICHIVER_CANDIDATE_ROOT/network-proof"
"""


def _require_native_codex_0148() -> Path:
    codex = shutil.which("codex")
    if codex is None or platform.system() != "Linux":
        pytest.skip("Codex Linux sandbox is required")
    version = subprocess.run(
        [codex, "--version"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if version.returncode != 0 or "codex-cli 0.148." not in version.stdout:
        pytest.skip("integration canary is pinned to Codex CLI 0.148")
    return _resolve_native_codex_helper(codex)


def _require_binary(name: str) -> Path:
    raw_path = shutil.which(name)
    if raw_path is None:
        pytest.skip(f"{name} is required")
    # Preserve argv[0]-sensitive launcher links such as Debian's psql wrapper.
    path = Path(os.path.abspath(raw_path))
    if not path.is_file() or not os.access(path, os.X_OK):
        pytest.skip(f"{name} is required")
    return path


def _direct_capabilities(
    tmp_path: Path,
    *,
    application_dsn: str,
) -> tuple[DirectAuthoringCapabilities, Path]:
    inputs = tmp_path / "direct-inputs"
    source = inputs / "source"
    approved = inputs / "approved"
    packfiles = inputs / "packfiles"
    for path in (source, approved, packfiles):
        path.mkdir(parents=True)
    return (
        DirectAuthoringCapabilities(
            application_dsn=application_dsn,
            artifact_packfile_root=packfiles,
            approved_knowledge_root=approved,
            source_read_paths=(source,),
        ),
        packfiles,
    )


def _run_direct_sandbox(
    tmp_path: Path,
    *,
    helper: Path,
    capabilities: DirectAuthoringCapabilities,
    script: str,
    extra_env: Mapping[str, str],
    base_env: Mapping[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    root = tmp_path / ("native-sandbox-" + secrets.token_hex(8))
    home = root / "home"
    candidate = root / "candidate"
    proposal = root / "proposal"
    history = root / "history"
    for path in (home, candidate, proposal, history):
        path.mkdir(parents=True, mode=0o700)
    config_path = home / "config.toml"
    config_path.write_text("", encoding="utf-8")
    config_path.chmod(0o600)

    access = capabilities.bind(
        candidate_workspace=candidate,
        knowledge_proposal_workspace=proposal,
        run_root=history,
    )
    profile_name = "aichiver_site_ai_b5_" + secrets.token_hex(16)
    config, _audit = _site_ai_codex_permission_profile_config(
        sandbox="workspace-write",
        native_helper=helper,
        discover_rtk=False,
        profile_name=profile_name,
        network_enabled=access.network_enabled,
        additional_read_paths=access.read_paths,
        additional_write_paths=(proposal,),
        allowed_network_domains=access.network_domains,
        allowed_unix_sockets=access.unix_sockets,
    )
    environment = provider.site_ai_codex_allowlisted_env(
        home=str(root),
        codex_home=str(home),
        base_env=(
            {"PATH": os.environ.get("PATH", os.defpath)}
            if base_env is None
            else base_env
        ),
        explicit_env={**access.environment, **extra_env},
    )
    completed = subprocess.run(
        [
            str(helper),
            "sandbox",
            "--cd",
            str(candidate),
            "--permission-profile",
            profile_name,
            "--config",
            config,
            "/bin/sh",
            "-c",
            script,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=environment,
        cwd=candidate,
    )
    return completed, candidate


def _assert_sandbox_succeeded(completed: subprocess.CompletedProcess[str]) -> None:
    assert completed.returncode == 0, {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


@contextmanager
def _http_fixture(
    responses: Mapping[str, bytes],
    *,
    host: str,
) -> Iterator[tuple[int, queue.Queue[str]]]:
    requests: queue.Queue[str] = queue.Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib callback name
            requests.put(self.path)
            response = responses.get(self.path)
            if response is None and self.path.startswith("http://"):
                response = responses.get("<proxy>")
            if response is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer((host, 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _private_ipv4() -> str:
    candidates: list[str] = []
    try:
        candidates.extend(
            item[4][0]
            for item in socket.getaddrinfo(
                socket.gethostname(),
                None,
                family=socket.AF_INET,
            )
        )
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            candidates.append(probe.getsockname()[0])
    except OSError:
        pass
    for candidate in dict.fromkeys(candidates):
        address = ipaddress.ip_address(candidate)
        if address.is_private and not address.is_loopback:
            return candidate
    pytest.skip("a private IPv4 address is required for the network canary")


def _postgres_socket(postgres_engine: Engine) -> tuple[Path, int]:
    with postgres_engine.connect() as connection:
        raw_directories = connection.scalar(text("SHOW unix_socket_directories"))
        port = int(connection.scalar(text("SHOW port")))
    for raw_directory in str(raw_directories).split(","):
        directory = Path(raw_directory.strip())
        if not directory.is_absolute():
            continue
        socket_path = directory / f".s.PGSQL.{port}"
        try:
            mode = socket_path.stat().st_mode
        except OSError:
            continue
        if stat.S_ISSOCK(mode):
            return directory.resolve(), port
    pytest.skip("the PostgreSQL Unix socket is not visible to the test host")


@pytest.mark.integration
def test_native_codex_0148_direct_authoring_can_select_the_application_database(
    postgres_engine: Engine,
    tmp_path: Path,
) -> None:
    codex = shutil.which("codex")
    if codex is None or shutil.which("psql") is None or platform.system() != "Linux":
        pytest.skip("Codex Linux sandbox and psql are required")
    version = subprocess.run(
        [codex, "--version"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if version.returncode != 0 or "codex-cli 0.148." not in version.stdout:
        pytest.skip("integration canary is pinned to Codex CLI 0.148")

    capabilities, _packfiles = _direct_capabilities(
        tmp_path,
        application_dsn=postgres_engine.url.render_as_string(hide_password=False),
    )
    result = _codex_permission_profile_status(
        codex,
        direct_capabilities=capabilities,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready", result
    assert all(result["checks"].values()), result
    assert result["checks"]["direct_production_sql"] is True
    assert result["checks"]["candidate_workspace_writable"] is True
    assert result["checks"]["knowledge_proposal_workspace_writable"] is True
    assert result["checks"]["custom_mcp_servers_absent"] is True


@pytest.mark.integration
def test_native_codex_0148_commits_full_ddl_dml_and_reads_exact_packfile_range(
    postgres_engine: Engine,
    tmp_path: Path,
) -> None:
    helper = _require_native_codex_0148()
    psql = _require_binary("psql")
    python = _require_binary("python3")
    application_dsn = postgres_engine.url.render_as_string(hide_password=False)
    capabilities, packfiles = _direct_capabilities(
        tmp_path,
        application_dsn=application_dsn,
    )
    expected_range = b"\x00raw-packfile-range\xff\x10"
    packfile = packfiles / "artifact-000001.pack"
    packfile.write_bytes(b"unrelated-prefix" + expected_range + b"unrelated-suffix")
    offset = len(b"unrelated-prefix")

    completed, candidate = _run_direct_sandbox(
        tmp_path,
        helper=helper,
        capabilities=capabilities,
        script=_SQL_AND_PACKFILE_CANARY,
        extra_env={
            "AICHIVER_TEST_PACKFILE": str(packfile),
            "AICHIVER_TEST_PACKFILE_HEX": expected_range.hex(),
            "AICHIVER_TEST_PACKFILE_OFFSET": str(offset),
            "AICHIVER_TEST_PACKFILE_SIZE": str(len(expected_range)),
            "AICHIVER_TEST_PSQL": str(psql),
            "AICHIVER_TEST_PYTHON": str(python),
        },
    )

    _assert_sandbox_succeeded(completed)
    assert (candidate / "pread-range.bin").read_bytes() == expected_range
    with postgres_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT id, payload, revision "
                "FROM authoring_b5_effect ORDER BY id"
            )
        ).tuples().all()
        columns = set(
            connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' "
                    "AND table_name = 'authoring_b5_effect'"
                )
            ).scalars()
        )
        transient = connection.scalar(
            text("SELECT to_regclass('public.authoring_b5_transient')")
        )
    assert rows == [(1, "after", 1)]
    assert columns == {"id", "payload", "revision"}
    assert transient is None


@pytest.mark.integration
def test_native_codex_0148_connects_to_application_database_by_unix_socket(
    postgres_engine: Engine,
    tmp_path: Path,
) -> None:
    helper = _require_native_codex_0148()
    psql = _require_binary("psql")
    socket_directory, port = _postgres_socket(postgres_engine)
    socket_url = (
        postgres_engine.url.set(drivername="postgresql", host="", port=port)
        .update_query_dict({"host": str(socket_directory)})
        .render_as_string(hide_password=False)
    )
    capabilities, _packfiles = _direct_capabilities(
        tmp_path,
        application_dsn=socket_url,
    )
    contract_paths = (
        tmp_path / "socket-contract-candidate",
        tmp_path / "socket-contract-proposal",
        tmp_path / "socket-contract-history",
    )
    for path in contract_paths:
        path.mkdir()
    access = capabilities.bind(
        candidate_workspace=contract_paths[0],
        knowledge_proposal_workspace=contract_paths[1],
        run_root=contract_paths[2],
    )
    expected_socket = (socket_directory / f".s.PGSQL.{port}").resolve()
    assert access.unix_sockets == (expected_socket,)

    completed, candidate = _run_direct_sandbox(
        tmp_path,
        helper=helper,
        capabilities=capabilities,
        script=_UNIX_SOCKET_CANARY,
        extra_env={
            "AICHIVER_TEST_PSQL": str(psql),
        },
    )

    _assert_sandbox_succeeded(completed)
    assert (candidate / "postgres-transport").read_text(encoding="utf-8") == (
        "unix\n"
    )


@pytest.mark.integration
def test_native_codex_0148_reaches_local_private_http_and_uses_proxy_environment(
    postgres_engine: Engine,
    tmp_path: Path,
) -> None:
    helper = _require_native_codex_0148()
    curl = _require_binary("curl")
    private_ip = _private_ipv4()
    capabilities, _packfiles = _direct_capabilities(
        tmp_path,
        application_dsn=postgres_engine.url.render_as_string(hide_password=False),
    )

    with (
        _http_fixture(
            {"/localhost": b"localhost-ok", "/private": b"private-ok"},
            host="0.0.0.0",
        ) as (origin_port, origin_requests),
        _http_fixture({"<proxy>": b"proxy-ok"}, host="127.0.0.1") as (
            proxy_port,
            proxy_requests,
        ),
    ):
        proxy_url = f"http://127.0.0.1:{proxy_port}"
        proxy_target = "http://b5-proxy.invalid/proxy-check"
        completed, candidate = _run_direct_sandbox(
            tmp_path,
            helper=helper,
            capabilities=capabilities,
            script=_NETWORK_CANARY,
            base_env={
                "PATH": os.environ.get("PATH", os.defpath),
                "HTTP_PROXY": proxy_url,
                "HTTPS_PROXY": proxy_url,
                "NO_PROXY": "",
                "http_proxy": proxy_url,
                "https_proxy": proxy_url,
                "no_proxy": "",
            },
            extra_env={
                "AICHIVER_TEST_CURL": str(curl),
                "AICHIVER_TEST_EXPECTED_PROXY": proxy_url,
                "AICHIVER_TEST_LOCALHOST_URL": (
                    f"http://localhost:{origin_port}/localhost"
                ),
                "AICHIVER_TEST_PRIVATE_URL": (
                    f"http://{private_ip}:{origin_port}/private"
                ),
                "AICHIVER_TEST_PROXY_TARGET_URL": proxy_target,
            },
        )

    _assert_sandbox_succeeded(completed)
    assert (candidate / "network-proof").read_text(encoding="utf-8") == (
        "network-ok\n"
    )
    assert [origin_requests.get_nowait(), origin_requests.get_nowait()] == [
        "/localhost",
        "/private",
    ]
    assert proxy_requests.get_nowait() == proxy_target
    assert origin_requests.empty()
    assert proxy_requests.empty()
