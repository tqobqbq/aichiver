from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys

import pytest

pytestmark = pytest.mark.integration


def test_package_netns_blocks_host_loopback_but_preserves_pathname_unix_ipc(
    tmp_path: Path,
) -> None:
    if platform.system() != "Linux" or shutil.which("bwrap") is None:
        pytest.skip("bubblewrap network namespaces are unavailable")

    ipc = tmp_path / "ipc"
    ipc.mkdir(mode=0o755)
    unix_path = ipc / "result.sock"
    unix_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    unix_listener.bind(os.fspath(unix_path))
    os.chmod(unix_path, 0o666)
    unix_listener.listen(1)

    loopback_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    loopback_listener.bind(("127.0.0.1", 0))
    loopback_listener.listen(1)
    loopback_listener.settimeout(0.2)
    loopback_port = loopback_listener.getsockname()[1]

    child = (
        "import json,os,pathlib,socket,sys; "
        "status=dict(line.split(':',1) for line in "
        "pathlib.Path('/proc/self/status').read_text(encoding='ascii').splitlines() "
        "if ':' in line); "
        "probe=socket.socket(socket.AF_INET,socket.SOCK_STREAM); "
        "probe.settimeout(0.3); "
        "connected=(probe.connect_ex(('127.0.0.1',int(sys.argv[1])))==0); "
        "probe.close(); "
        "payload=json.dumps({'connected':connected,"
        "'netns':os.stat('/proc/self/ns/net').st_ino,"
        "'caps':{key:int(status[key].strip(),16) for key in "
        "('CapInh','CapPrm','CapEff','CapBnd','CapAmb')}}).encode('ascii'); "
        "channel=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); "
        "channel.connect('/run/webarchiver/result.sock'); "
        "channel.sendall(payload); channel.close()"
    )
    argv = [
        shutil.which("bwrap"),
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "CAP_SETUID",
        "--cap-add",
        "CAP_SETGID",
        "--cap-add",
        "CAP_SETPCAP",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--dir",
        "/run",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--ro-bind",
        os.fspath(ipc),
        "/run/webarchiver",
        "/usr/bin/setpriv",
        "--reuid",
        "65534",
        "--regid",
        "65534",
        "--clear-groups",
        "--bounding-set=-all",
        "--inh-caps=-all",
        "--ambient-caps=-all",
        "--no-new-privs",
        sys.executable,
        "-I",
        "-c",
        child,
        str(loopback_port),
    ]

    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    unix_listener.settimeout(5)
    try:
        channel, _address = unix_listener.accept()
        with channel:
            payload = channel.recv(4096)
        stdout, stderr = process.communicate(timeout=5)
        try:
            loopback_listener.accept()
        except TimeoutError:
            host_loopback_reached = False
        else:
            host_loopback_reached = True
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
        unix_listener.close()
        loopback_listener.close()

    assert process.returncode == 0, (stdout, stderr)
    result = json.loads(payload)
    assert result == {
        "connected": False,
        "netns": result["netns"],
        "caps": {
            "CapInh": 0,
            "CapPrm": 0,
            "CapEff": 0,
            "CapBnd": 0,
            "CapAmb": 0,
        },
    }
    assert result["netns"] != os.stat("/proc/self/ns/net").st_ino
    assert host_loopback_reached is False
