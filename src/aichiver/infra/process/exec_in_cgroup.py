"""Join the host-created cgroup before the command can execute or fork."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import signal
import sys


def main() -> None:
    cgroup, owner_pid, *command = sys.argv[1:]
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    if os.getppid() != int(owner_pid):
        raise SystemExit(125)
    (Path(cgroup) / "cgroup.procs").write_text(str(os.getpid()), encoding="ascii")
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    main()
