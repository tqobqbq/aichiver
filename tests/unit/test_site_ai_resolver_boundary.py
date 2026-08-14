from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest

from webarchiver.site_ai import resolver_boundary as resolver


def _config() -> dict[str, object]:
    return resolver.resolver_config_generation()


def _service() -> resolver._ServiceIdentity:
    return resolver._ServiceIdentity(
        main_pid=os.getpid(),
        main_pid_start_time="123",
        control_group="/system.slice/example.service",
    )


def _boundary(tmp_path: Path) -> resolver.ResolverBoundary:
    runtime = tmp_path / "resolver"
    runtime.mkdir(mode=0o700)
    resolv_file = runtime / "resolv.conf"
    resolv_file.write_text(
        "nameserver 127.88.47.29\noptions timeout:5 attempts:2\n",
        encoding="ascii",
    )
    resolv_file.chmod(0o600)
    return resolver.ResolverBoundary(
        unit="webarchiver-site-ai-resolver-1-0123456789abcdef.service",
        address="127.88.47.29",
        runtime_root=runtime,
        resolv_file=resolv_file,
        environment_file=runtime / "proxy.env",
        config_generation=_config(),
        activation_id_sha256="a" * 64,
        owner_pid=os.getpid(),
        owner_mount_namespace=(10, 11),
        service=_service(),
        runtime_lease=resolver._open_runtime_root_lease(runtime),
    )


def _observation(config: dict[str, object], *, activation: str = "a" * 64) -> dict[str, object]:
    digest = resolver.safe_resolver_config_generation_sha256(config)
    assert digest is not None
    return {
        "status": "ready",
        "profile": resolver.RESOLVER_OBSERVATION_PROFILE,
        "config_generation_sha256": digest,
        "activation_id_sha256": activation,
        "fresh_daemon_observed": True,
        "service_active_observed": True,
        "main_pid_observed": True,
        "cgroup_membership_observed": True,
        "environment_file_absent_observed": True,
        "direct_dns_answer_observed": True,
        "mount_namespace_private_observed": True,
        "resolv_conf_read_only_observed": True,
        "getaddrinfo_observed": True,
        "application_dns_only": True,
        "connection_level_ssrf_closed": False,
        "proxy_secondary_resolution_pinned": False,
    }


def test_static_generation_is_value_free_and_contains_no_observation_or_proc_claim() -> None:
    config = _config()

    assert config == resolver.validate_resolver_config_generation(config)
    assert config == resolver.validate_resolver_receipt(config)
    assert resolver.safe_resolver_config_generation_sha256(config) == hashlib.sha256(
        json.dumps(
            config,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    encoded = json.dumps(config, sort_keys=True)
    assert "20171" not in encoded
    assert "127.0.0.1" not in encoded
    assert "unit" not in config
    assert "address" not in config
    assert "fresh_daemon" not in config
    assert "environment_file_removed" not in config
    assert "proc" not in encoded


@pytest.mark.parametrize(
    ("key", "replacement"),
    (
        ("cache_enabled", True),
        ("monitoring_enabled", True),
        ("proxy_argument_exposed", True),
        ("proxy_log_enabled", True),
        ("implementation_sha256", "f" * 63),
        ("connection_level_ssrf_closed", True),
        ("proxy_secondary_resolution_pinned", True),
    ),
)
def test_static_generation_rejects_weakened_or_overclaimed_identity(
    key: str,
    replacement: object,
) -> None:
    config = _config()
    config[key] = replacement

    assert resolver.safe_resolver_config_generation_sha256(config) is None
    with pytest.raises(resolver.ResolverBoundaryError, match="generation"):
        resolver.validate_resolver_config_generation(config)


def test_fresh_observations_link_same_generation_but_different_activations() -> None:
    config = _config()
    preflight = _observation(config, activation="a" * 64)
    run = _observation(config, activation="b" * 64)

    assert resolver.validate_resolver_observation(
        preflight, config_generation=config
    ) == preflight
    assert resolver.validate_resolver_observation(
        run, config_generation=config
    ) == run
    assert preflight["config_generation_sha256"] == run["config_generation_sha256"]
    assert preflight["activation_id_sha256"] != run["activation_id_sha256"]

    forged = copy.deepcopy(run)
    forged["getaddrinfo_observed"] = False
    with pytest.raises(resolver.ResolverBoundaryError, match="observation"):
        resolver.validate_resolver_observation(forged, config_generation=config)


def test_start_argv_never_contains_proxy_coordinate_or_monitoring_flag(
    tmp_path: Path,
) -> None:
    environment_file = tmp_path / "proxy.env"
    argv = resolver._systemd_start_argv(
        unit="webarchiver-site-ai-resolver-1-0123456789abcdef.service",
        address="127.88.47.29",
        environment_file=environment_file,
    )

    assert all("20171" not in item for item in argv)
    assert all("monitoring_listen_addr" not in item for item in argv)
    assert f"--property=EnvironmentFile={environment_file}" in argv
    assert "--property=StandardOutput=null" in argv
    assert "--property=StandardError=null" in argv
    assert "--property=IPAddressDeny=any" in argv
    assert "--property=SocketBindAllow=ipv4:udp:53" in argv
    assert "-enable_cache=false" in argv


def test_start_observes_service_before_unlink_and_returns_fresh_activation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / "resolver"
    events: list[str] = []
    service = _service()
    config = _config()
    monkeypatch.setattr(
        resolver, "resolver_config_generation", lambda: copy.deepcopy(config)
    )
    monkeypatch.setattr(resolver, "_allocate_loopback_address", lambda: "127.88.47.29")
    monkeypatch.setattr(resolver, "_service_snapshot", lambda _unit: {
        "LoadState": "not-found",
        "ActiveState": "inactive",
        "SubState": "dead",
        "MainPID": "0",
        "ControlGroup": "",
    })
    monkeypatch.setattr(
        resolver, "_run_host_command", lambda _argv, timeout: events.append("start")
    )

    def active(_unit: str, *, timeout: float) -> resolver._ServiceIdentity:
        assert (runtime / "proxy.env").is_file()
        events.append("active")
        return service

    monkeypatch.setattr(resolver, "_wait_service_active", active)
    monkeypatch.setattr(
        resolver, "_prove_resolver_answers", lambda _address: events.append("dns")
    )

    boundary = resolver.start_resolver_boundary(
        proxy_url="http://127.0.0.1:20171",
        runtime_root=runtime,
    )

    assert events == ["start", "active", "dns"]
    assert not boundary.environment_file.exists()
    assert boundary.service == service
    assert boundary.activation_id_sha256 == resolver._activation_id_sha256(
        config_generation=boundary.config_generation,
        unit=boundary.unit,
        service=boundary.service,
        owner_mount_namespace=boundary.owner_mount_namespace,
    )


def test_process_absence_only_accepts_enoent_or_pid_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(resolver, "_process_start_time", lambda _pid: "new")
    assert resolver._same_process_is_alive(42, "old") is False

    absent = resolver._ProcessIdentityAbsent("gone")
    monkeypatch.setattr(
        resolver,
        "_process_start_time",
        lambda _pid: (_ for _ in ()).throw(absent),
    )
    assert resolver._same_process_is_alive(42, "old") is False

    for failure in (
        resolver.ResolverBoundaryError("EACCES"),
        resolver.ResolverBoundaryError("EIO"),
        resolver.ResolverBoundaryError("malformed"),
    ):
        monkeypatch.setattr(
            resolver,
            "_process_start_time",
            lambda _pid, current=failure: (_ for _ in ()).throw(current),
        )
        with pytest.raises(resolver.ResolverBoundaryError):
            resolver._same_process_is_alive(42, "old")


def test_service_requested_without_identity_never_claims_pid_or_cgroup_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    absent_snapshot = {
        "LoadState": "not-found",
        "ActiveState": "inactive",
        "SubState": "dead",
        "MainPID": "0",
        "ControlGroup": "",
    }
    monkeypatch.setattr(resolver, "_service_snapshot", lambda _unit: absent_snapshot)
    monkeypatch.setattr(resolver, "_wait_unit_absent", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        resolver, "_run_host_command_allow_failure", lambda *_args, **_kwargs: 0
    )

    with pytest.raises(resolver.ResolverBoundaryError) as raised:
        resolver._stop_unit_and_prove_absent(
            "webarchiver-site-ai-resolver-1-0123456789abcdef.service",
            expected_service=None,
            service_requested=True,
        )

    assert raised.value.resolver_service_cleanup_proof == {  # type: ignore[attr-defined]
        "unit_absent": True,
        "main_pid_absent": False,
        "cgroup_processes_absent": False,
    }


def test_runtime_cleanup_rejects_path_replacement_and_keeps_original_bound(
    tmp_path: Path,
) -> None:
    root = tmp_path / "resolver"
    root.mkdir(mode=0o700)
    lease = resolver._open_runtime_root_lease(root)
    moved = tmp_path / "moved-original"
    root.rename(moved)
    root.mkdir(mode=0o700)

    with pytest.raises(resolver.ResolverBoundaryError, match="runtime root cleanup"):
        resolver._cleanup_runtime_root(root, runtime_lease=lease)

    assert root.is_dir()
    assert moved.is_dir()


def test_start_rejects_preexisting_runtime_root_without_touching_canary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "resolver"
    root.mkdir(mode=0o700)
    canary = root / "operator-canary.txt"
    canary.write_bytes(b"must remain byte-for-byte intact")
    host_calls: list[object] = []
    monkeypatch.setattr(
        resolver,
        "_run_host_command",
        lambda *args, **_kwargs: host_calls.append(args),
    )

    with pytest.raises(
        resolver.ResolverBoundaryError,
        match="runtime root is unavailable",
    ):
        resolver.start_resolver_boundary(
            proxy_url="http://127.0.0.1:20171",
            runtime_root=root,
        )

    assert root.is_dir()
    assert canary.read_bytes() == b"must remain byte-for-byte intact"
    assert set(root.iterdir()) == {canary}
    assert host_calls == []


def test_worker_classifies_post_unshare_failure_as_body_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = _boundary(tmp_path)
    primary = OSError("bind failed")
    primary.resolver_namespace_entered = True  # type: ignore[attr-defined]
    monkeypatch.setattr(
        resolver,
        "_resolver_mount_namespace",
        lambda _boundary: (_ for _ in ()).throw(primary),
    )
    exits: list[int] = []
    monkeypatch.setattr(resolver.os, "getpid", lambda: boundary.owner_pid + 1)
    monkeypatch.setattr(resolver.os, "getppid", lambda: boundary.owner_pid)
    monkeypatch.setattr(
        resolver.os,
        "_exit",
        lambda code: (_ for _ in ()).throw(SystemExit(exits.append(code) or code)),
    )

    with pytest.raises(SystemExit):
        resolver.run_resolver_namespace_worker(boundary, ready=lambda _receipt: None)

    assert exits == [resolver.RESOLVER_NAMESPACE_BODY_EXIT]


def test_start_primary_error_is_preserved_and_cleanup_debt_is_attached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary = OSError("start failed")
    cleanup = resolver.ResolverBoundaryError("cleanup failed")
    cleanup.resolver_cleanup_receipt = resolver.resolver_cleanup_receipt(  # type: ignore[attr-defined]
        ready=False
    )
    monkeypatch.setattr(resolver, "resolver_config_generation", lambda: {"generation": 1})
    monkeypatch.setattr(resolver, "_allocate_loopback_address", lambda: "127.88.47.29")
    monkeypatch.setattr(resolver, "_service_snapshot", lambda _unit: {
        "LoadState": "not-found",
        "ActiveState": "inactive",
        "SubState": "dead",
        "MainPID": "0",
        "ControlGroup": "",
    })
    monkeypatch.setattr(
        resolver,
        "_run_host_command",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(primary),
    )
    monkeypatch.setattr(
        resolver,
        "_cleanup_boundary_state",
        lambda **_kwargs: (_ for _ in ()).throw(cleanup),
    )

    with pytest.raises(OSError, match="start failed") as raised:
        resolver.start_resolver_boundary(
            proxy_url="http://127.0.0.1:20171",
            runtime_root=tmp_path / "resolver",
        )

    assert raised.value is primary
    assert raised.value.resolver_cleanup_failed is True  # type: ignore[attr-defined]
    assert raised.value.resolver_cleanup_receipt["status"] == "failed"  # type: ignore[attr-defined]


@pytest.mark.parametrize("failure_step", ("rprivate", "bind", "remount", "probe"))
def test_namespace_every_partial_failure_restores_original_inode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_step: str,
) -> None:
    boundary = _boundary(tmp_path)
    state = {"identity": (10, 11), "calls": 0, "restores": 0}
    monkeypatch.setattr(resolver, "_open_mount_namespace", lambda: os.open("/dev/null", os.O_RDONLY))
    monkeypatch.setattr(resolver, "_namespace_fd_identity", lambda _fd: (10, 11))
    monkeypatch.setattr(resolver, "_mount_namespace_identity", lambda: state["identity"])

    def unshare(_flag: int) -> None:
        state["identity"] = (20, 21)

    monkeypatch.setattr(resolver.os, "unshare", unshare)

    def command(_argv: tuple[str, ...], *, timeout: float) -> None:
        state["calls"] += 1
        names = {1: "rprivate", 2: "bind", 3: "remount"}
        if names[state["calls"]] == failure_step:
            raise OSError(failure_step)

    monkeypatch.setattr(resolver, "_run_host_command", command)
    monkeypatch.setattr(resolver, "_require_service_identity", lambda *_args: None)
    monkeypatch.setattr(resolver, "_prove_resolv_conf_read_only", lambda _address: None)

    def probe() -> None:
        if failure_step == "probe":
            raise OSError("probe")

    monkeypatch.setattr(resolver, "_prove_getaddrinfo_uses_boundary", probe)

    def restore(_fd: int, expected: tuple[int, int]) -> None:
        state["restores"] += 1
        state["identity"] = expected

    monkeypatch.setattr(resolver, "_restore_mount_namespace", restore)

    with pytest.raises(OSError, match=failure_step):
        with resolver._resolver_mount_namespace(boundary):
            pytest.fail("partial namespace was yielded")

    assert state["identity"] == (10, 11)
    assert state["restores"] == 1


def test_namespace_success_yields_observation_and_restores_after_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = _boundary(tmp_path)
    state = {"identity": (10, 11), "restores": 0}
    monkeypatch.setattr(resolver, "_open_mount_namespace", lambda: os.open("/dev/null", os.O_RDONLY))
    monkeypatch.setattr(resolver, "_namespace_fd_identity", lambda _fd: (10, 11))
    monkeypatch.setattr(resolver, "_mount_namespace_identity", lambda: state["identity"])
    monkeypatch.setattr(
        resolver.os,
        "unshare",
        lambda _flag: state.update(identity=(20, 21)),
    )
    monkeypatch.setattr(resolver, "_run_host_command", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(resolver, "_require_service_identity", lambda *_args: None)
    monkeypatch.setattr(resolver, "_prove_resolv_conf_read_only", lambda _address: None)
    monkeypatch.setattr(resolver, "_prove_getaddrinfo_uses_boundary", lambda: None)

    def restore(_fd: int, expected: tuple[int, int]) -> None:
        state["restores"] += 1
        state["identity"] = expected

    monkeypatch.setattr(resolver, "_restore_mount_namespace", restore)

    with resolver._resolver_mount_namespace(boundary) as observation:
        assert state["identity"] == (20, 21)
        assert observation["activation_id_sha256"] == "a" * 64
        assert observation["getaddrinfo_observed"] is True

    assert state["identity"] == (10, 11)
    assert state["restores"] == 1


def test_namespace_rollback_failure_never_replaces_primary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = _boundary(tmp_path)
    primary = OSError("bind failed")
    rollback = OSError("setns failed")
    monkeypatch.setattr(resolver, "_open_mount_namespace", lambda: os.open("/dev/null", os.O_RDONLY))
    monkeypatch.setattr(resolver, "_namespace_fd_identity", lambda _fd: (10, 11))
    monkeypatch.setattr(resolver, "_mount_namespace_identity", lambda: (20, 21))
    monkeypatch.setattr(
        resolver,
        "_enter_resolver_mount_namespace_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(primary),
    )
    monkeypatch.setattr(
        resolver,
        "_restore_mount_namespace",
        lambda *_args: (_ for _ in ()).throw(rollback),
    )

    with pytest.raises(OSError, match="bind failed") as raised:
        with resolver._resolver_mount_namespace(boundary):
            pass

    assert raised.value is primary
    assert raised.value.resolver_namespace_restore_failed is True  # type: ignore[attr-defined]


def test_namespace_identity_probe_failure_keeps_primary_and_attempts_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = _boundary(tmp_path)
    primary = OSError("bind failed")
    probe = OSError("identity probe failed")
    restores: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(
        resolver,
        "_open_mount_namespace",
        lambda: os.open("/dev/null", os.O_RDONLY),
    )
    monkeypatch.setattr(resolver, "_namespace_fd_identity", lambda _fd: (10, 11))
    monkeypatch.setattr(
        resolver,
        "_enter_resolver_mount_namespace_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(primary),
    )
    monkeypatch.setattr(
        resolver,
        "_mount_namespace_identity",
        lambda: (_ for _ in ()).throw(probe),
    )
    monkeypatch.setattr(
        resolver,
        "_restore_mount_namespace",
        lambda fd, expected: restores.append((fd, expected)),
    )

    with pytest.raises(OSError, match="bind failed") as raised:
        with resolver._resolver_mount_namespace(boundary):
            pytest.fail("failed namespace entry was yielded")

    assert raised.value is primary
    assert raised.value.resolver_namespace_entered is True  # type: ignore[attr-defined]
    assert raised.value.resolver_namespace_identity_probe_failed is True  # type: ignore[attr-defined]
    assert raised.value.resolver_namespace_identity_probe_failure is probe  # type: ignore[attr-defined]
    assert len(restores) == 1
    assert restores[0][1] == (10, 11)


def test_cleanup_proves_unit_pid_cgroup_and_runtime_root_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = _boundary(tmp_path)
    (boundary.runtime_root / "proxy.env").write_text("x", encoding="ascii")
    service_proof = {
        "unit_absent": True,
        "main_pid_absent": True,
        "cgroup_processes_absent": True,
    }
    monkeypatch.setattr(
        resolver, "_stop_unit_and_prove_absent", lambda *_args, **_kwargs: service_proof
    )

    receipt = resolver.stop_resolver_boundary(boundary)

    assert receipt == {
        "status": "ready",
        "profile": resolver.RESOLVER_CLEANUP_PROFILE,
        **service_proof,
        "runtime_root_absent": True,
    }
    assert not boundary.runtime_root.exists()


def test_cleanup_attempts_runtime_cleanup_when_service_proof_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = _boundary(tmp_path)
    service_error = resolver.ResolverBoundaryError("unit remained")
    service_error.resolver_service_cleanup_proof = {  # type: ignore[attr-defined]
        "unit_absent": False,
        "main_pid_absent": False,
        "cgroup_processes_absent": False,
    }
    monkeypatch.setattr(
        resolver,
        "_stop_unit_and_prove_absent",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(service_error),
    )

    with pytest.raises(resolver.ResolverBoundaryError) as raised:
        resolver.stop_resolver_boundary(boundary)

    assert not boundary.runtime_root.exists()
    assert raised.value.resolver_cleanup_receipt == {  # type: ignore[attr-defined]
        "status": "failed",
        "profile": resolver.RESOLVER_CLEANUP_PROFILE,
        "unit_absent": False,
        "main_pid_absent": False,
        "cgroup_processes_absent": False,
        "runtime_root_absent": True,
    }


def test_runtime_cleanup_refuses_unknown_entry_and_does_not_follow_symlink(
    tmp_path: Path,
) -> None:
    root = tmp_path / "resolver"
    root.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.write_text("preserve", encoding="ascii")
    (root / "resolv.conf").symlink_to(outside)
    (root / "unknown").write_text("unknown", encoding="ascii")
    lease = resolver._open_runtime_root_lease(root)

    with pytest.raises(resolver.ResolverBoundaryError, match="runtime root cleanup"):
        resolver._cleanup_runtime_root(root, runtime_lease=lease)

    assert outside.read_text(encoding="ascii") == "preserve"
    assert root.exists()
    assert (root / "unknown").exists()
    assert not (root / "resolv.conf").exists()


def test_real_namespace_setns_round_trip_smoke() -> None:
    """No daemon, model, report, candidate, artifact, or session is touched."""

    source = r"""
import os
fd = os.open('/proc/self/ns/mnt', os.O_RDONLY | os.O_CLOEXEC)
before = os.fstat(fd)
os.unshare(os.CLONE_NEWNS)
during = os.stat('/proc/self/ns/mnt')
assert (during.st_dev, during.st_ino) != (before.st_dev, before.st_ino)
os.setns(fd, os.CLONE_NEWNS)
after = os.stat('/proc/self/ns/mnt')
assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
os.close(fd)
"""
    completed = subprocess.run(
        ("/usr/bin/python3", "-B", "-c", source),
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
