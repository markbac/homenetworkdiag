"""When MeshLens itself is loading the network (D-47).

The address sweep, service and port scans and the full router poll send bursts of traffic and keep the
router busy. Pings taken in the same minute measure MeshLens, not the network, so the ping monitor marks those
minutes ``busy`` and the latency rules leave them out. Spans are kept in memory: only the minute being
filled needs them.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from typing import Iterator

SETTLE_S = 30          # after a burst ends, replies stay slow a little longer
_lock = threading.Lock()
_spans: deque[list] = deque(maxlen=500)   # [kind, start, end or None while running]


def begin(kind: str, now: float | None = None) -> list:
    span = [kind, now or time.time(), None]
    with _lock:
        _spans.append(span)
    return span


def end(span: list, now: float | None = None) -> None:
    with _lock:
        span[2] = now or time.time()


@contextmanager
def activity(kind: str) -> Iterator[None]:
    span = begin(kind)
    try:
        yield
    finally:
        end(span)


def marks(kind: str):
    """Decorator: the call counts as MeshLens loading the network."""
    import functools

    def wrap(fn):
        @functools.wraps(fn)
        def inner(*a, **kw):
            with activity(kind):
                return fn(*a, **kw)
        return inner
    return wrap


def overlapping(a: float, b: float, now: float | None = None) -> list[str]:
    """Kinds of activity that ran (or still run) between ``a`` and ``b``, allowing ``SETTLE_S`` after each."""
    now = now or time.time()
    with _lock:
        spans = list(_spans)
    return sorted({k for k, s, e in spans if s < b and (now if e is None else e) + SETTLE_S > a})


def reset() -> None:
    with _lock:
        _spans.clear()
