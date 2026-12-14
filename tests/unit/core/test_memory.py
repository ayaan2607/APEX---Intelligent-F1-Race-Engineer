"""Peak memory measurement."""

from __future__ import annotations

from apex.core.memory import peak_memory_bytes


def test_peak_memory_is_reported_and_grows_with_allocation() -> None:
    before = peak_memory_bytes()
    assert before is not None
    assert before > 1 << 20
    block = bytearray(64 << 20)  # 64 MB, touched so it is resident
    block[::4096] = b"x" * len(block[::4096])
    after = peak_memory_bytes()
    assert after is not None
    assert after >= before + (32 << 20)
