"""Peak memory measurement."""

from __future__ import annotations

import subprocess
import sys

from apex.core.memory import peak_memory_bytes

# Run in a fresh interpreter: inside the test session the peak may already be far
# above anything this test allocates (on Linux the full suite peaks near 700 MB),
# and a peak only grows when a new allocation exceeds it.
_CHILD = """
from apex.core.memory import peak_memory_bytes
before = peak_memory_bytes()
block = bytearray(64 << 20)  # 64 MB, touched so it is resident
block[::4096] = b"x" * len(block[::4096])
after = peak_memory_bytes()
print(before, after)
"""


def test_peak_memory_is_reported_and_never_decreases() -> None:
    first = peak_memory_bytes()
    assert first is not None
    assert first > 1 << 20
    second = peak_memory_bytes()
    assert second is not None
    assert second >= first


def test_peak_memory_grows_with_allocation() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CHILD], capture_output=True, text=True, check=True, timeout=60
    )
    before, after = (int(v) for v in result.stdout.split())
    assert after >= before + (32 << 20)
