"""Keep Windows awake while a run is in progress (the Windows equivalent of macOS `caffeinate -dims`).

Uses SetThreadExecutionState: the PC won't go to sleep and the display won't turn off while this
process runs. Windows restores normal power behaviour automatically when the process exits.
On other systems this is a no-op.
"""
from __future__ import annotations

import logging
import sys

log = logging.getLogger("keepawake")

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_AWAYMODE_REQUIRED = 0x00000040


def enable() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    ok = ctypes.windll.kernel32.SetThreadExecutionState(flags | ES_AWAYMODE_REQUIRED)
    if not ok:   # away mode is not supported on every PC; retry without it
        ok = ctypes.windll.kernel32.SetThreadExecutionState(flags)
    if ok:
        log.info("Keep-awake on: Windows will not sleep or turn off the display during this run")
    else:
        log.warning("Could not enable keep-awake; set Power & battery > Screen and sleep to 'Never'")
    return bool(ok)


def disable() -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
