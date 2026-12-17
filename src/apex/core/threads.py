"""How many threads numerical libraries use in processes started from here."""

from __future__ import annotations

import os


def one_thread_per_library() -> None:
    """Let processes started from now on calculate with one thread per library.

    By default NumPy and scikit-learn use as many threads as there are processors. For the many
    small calculations behind advice these mostly wait for each other, and when other programs
    run they can hold up a calculation for minutes. Changes nothing in this process, whose
    libraries are loaded, and nothing that was set on purpose.
    """
    os.environ.setdefault("OMP_NUM_THREADS", "1")


__all__ = ["one_thread_per_library"]
