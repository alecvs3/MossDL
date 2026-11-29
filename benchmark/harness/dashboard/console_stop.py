"""Send Ctrl+C to a runner's private console (helper process for procs.stop).

    python -m harness.dashboard.console_stop <runner pid> <allowed pid>...

Refuses (exit 3) when the console is shared with any process outside the allowed list, so
Ctrl+C can never reach a terminal the operator is using.
"""

from __future__ import annotations

import ctypes
import os
import sys


def main(argv: list[str]) -> int:
    pid, allowed = int(argv[0]), {int(a) for a in argv} | {os.getpid()}
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        return 2  # no console to attach to
    buffer = (ctypes.c_uint32 * 256)()
    count = kernel32.GetConsoleProcessList(buffer, 256)
    sharing = set(buffer[:min(count, 256)])
    if not 0 < count <= 256 or not sharing <= allowed:
        return 3
    kernel32.SetConsoleCtrlHandler(None, True)  # this helper ignores the Ctrl+C it is about to send
    return 0 if kernel32.GenerateConsoleCtrlEvent(0, 0) else 4


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
