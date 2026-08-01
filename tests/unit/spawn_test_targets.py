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
