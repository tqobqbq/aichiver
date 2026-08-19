"""Import-light targets for multiprocessing spawn lifecycle tests.

Keep this module limited to the standard library.  A ``spawn`` child imports
the module that owns its target before entering the target; placing lifecycle
fixtures in the large test modules makes their deadlines measure unrelated
SQLAlchemy/application import time instead of process termination behavior.
"""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def echo_envelope(envelope: dict[str, object]) -> dict[str, object]:
    return {"pid": os.getpid(), "value": envelope.get("value")}


def fail_operation(envelope: dict[str, object]) -> object:
    del envelope
    raise ValueError("expected worker failure")


def exit_without_result(envelope: dict[str, object]) -> object:
    del envelope
    os._exit(19)


def sleep_operation(envelope: dict[str, object]) -> None:
    time.sleep(float(envelope["seconds"]))


def return_with_process_state(envelope: dict[str, object]) -> dict[str, object]:
    marker = Path(str(envelope["atexit_marker"]))
    descendant_pid_path = Path(str(envelope["descendant_pid_path"]))
    import atexit
    import threading

    atexit.register(marker.write_text, "ran", encoding="utf-8")
    thread = threading.Thread(target=time.sleep, args=(30,), daemon=False)
    thread.start()
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)",
        ]
    )
    descendant_pid_path.write_text(str(child.pid), encoding="utf-8")
    return {"worker_pid": os.getpid(), "descendant_pid": child.pid}


def run_with_term_ignoring_descendant(pid_path: str) -> None:
    """Own a process group whose leader exits on TERM but child does not."""

    os.setsid()
    code = (
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(30)\n"
    )
    subprocess.Popen([sys.executable, "-c", code, pid_path])
    time.sleep(30)


def blocking_worker(connection, operation: str, request: object) -> None:
    """Publish readiness, ignore TERM, and attempt a deliberately late write."""

    if os.name == "posix":
        os.setsid()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    extra = request.extra
    Path(str(extra["started_path"])).write_text(
        f"{os.getpid()}:{time.monotonic()}",
        encoding="utf-8",
    )
    time.sleep(float(extra["late_delay_seconds"]))
    Path(str(extra["late_path"])).write_text(operation, encoding="utf-8")
    connection.close()
