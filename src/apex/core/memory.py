"""Peak memory of the current process, for recording memory budgets in run stats."""

from __future__ import annotations

import ctypes
import importlib
import os
import sys
from ctypes import wintypes
from typing import Any


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def peak_memory_bytes() -> int | None:
    """Peak resident memory of this process so far, or ``None`` if unavailable.

    Windows: peak working set (``GetProcessMemoryInfo``). Linux: ``VmHWM`` from
    ``/proc/self/status``. ``ru_maxrss`` is not used there because it survives
    ``exec``, so a child would report its parent's peak. Other POSIX: ``ru_maxrss``
    (kilobytes, bytes on macOS). Includes memory used by native libraries
    such as Polars, which ``tracemalloc`` would miss.
    """
    # ``os.name`` rather than ``sys.platform`` keeps both branches type-checked on
    # every platform (CI runs on Linux, development on Windows).
    if os.name == "nt":
        return _windows_peak()
    return _posix_peak()


def _windows_peak() -> int | None:
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    win_dll: Any = getattr(ctypes, "WinDLL")  # noqa: B009 - absent on POSIX
    psapi, kernel = win_dll("psapi"), win_dll("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetCurrentProcess.argtypes = []
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ProcessMemoryCounters),
        wintypes.DWORD,
    ]
    ok = psapi.GetProcessMemoryInfo(
        kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    return int(counters.PeakWorkingSetSize) if ok else None


def _linux_peak() -> int | None:
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _posix_peak() -> int | None:
    if sys.platform.startswith("linux"):
        peak = _linux_peak()
        if peak is not None:
            return peak
    try:
        resource: Any = importlib.import_module("resource")
    except ImportError:
        return None
    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak if sys.platform == "darwin" else peak * 1024


__all__ = ["peak_memory_bytes"]
