"""One limit on how many task containers run at once, across the whole backend.

Every Harbor job, every Tier 0 probe container and every image build takes slots here before it
starts and gives them back when it ends, so stages can be started freely (by the UI or a batch
driver) and the machine still never runs more than MAX_CONTAINERS at a time. Three guards:

- the count (`settings.max_containers`; 1 keeps the old one-at-a-time behaviour);
- free memory: a container starts only when /proc/meminfo's MemAvailable is at least
  `settings.min_free_memory_mb` (Linux only; elsewhere, e.g. Docker Desktop's VM, it is not
  checked). When nothing else holds a slot the start goes ahead anyway, since waiting could
  never free memory that this backend does not hold;
- a gap of `settings.container_start_gap_sec` after the previous start while other containers
  are running, because simultaneous starts caused EnvironmentStartTimeoutError.

Waiters are served first come, first served, so a stage that needs every slot (the CPU-load
Oracle) is not starved by a stream of single-slot requests. Works from asyncio code (`slots`)
and from worker threads (`slots_blocking`), sharing one state. Never nest two acquisitions in one
flow of work: the inner one could wait for a slot the outer one holds.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from app.config import get_settings

settings = get_settings()

_POLL_SEC = 1.0

_lock = threading.Lock()
_queue: deque[int] = deque()
_tickets = itertools.count(1)
_in_use = 0
_last_start = 0.0


def limit() -> int:
    return max(1, int(settings.max_containers or 1))


def available_memory_mb() -> int | None:
    """MemAvailable from /proc/meminfo, or None where it cannot be read (macOS, Windows)."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def in_use() -> int:
    return _in_use


def _try_take(ticket: int, n: int) -> bool:
    global _in_use, _last_start
    with _lock:
        if not _queue or _queue[0] != ticket:
            return False
        if _in_use + n > limit():
            return False
        if _in_use > 0:
            now = time.monotonic()
            if now - _last_start < max(0, settings.container_start_gap_sec):
                return False
            if settings.min_free_memory_mb > 0:
                free = available_memory_mb()
                if free is not None and free < settings.min_free_memory_mb:
                    return False
        _queue.popleft()
        _in_use += n
        _last_start = time.monotonic()
        return True


def _release(n: int) -> None:
    global _in_use
    with _lock:
        _in_use = max(0, _in_use - n)


def _enqueue() -> int:
    ticket = next(_tickets)
    with _lock:
        _queue.append(ticket)
    return ticket


def _leave(ticket: int) -> None:
    with _lock:
        try:
            _queue.remove(ticket)
        except ValueError:
            pass


def granted(n: int | None) -> int:
    """How many slots a request for `n` gets: at least 1, at most the limit (None = all of them)."""
    return limit() if n is None else max(1, min(int(n), limit()))


@asynccontextmanager
async def slots(n: int | None = 1):
    """Hold `n` slots (None = every slot, for work that must run alone) while the block runs.
    Yields the number granted, which callers use as Harbor's --n-concurrent."""
    want = granted(n)
    ticket = _enqueue()
    try:
        while not _try_take(ticket, want):
            await asyncio.sleep(_POLL_SEC)
    except BaseException:
        _leave(ticket)
        raise
    try:
        yield want
    finally:
        _release(want)


@contextmanager
def slots_blocking(n: int | None = 1, should_stop=None):
    """The same for worker threads. `should_stop` lets a cancelled stage stop waiting."""
    want = granted(n)
    ticket = _enqueue()
    try:
        while not _try_take(ticket, want):
            if should_stop is not None and should_stop():
                raise InterruptedError("stopped while waiting for a container slot")
            time.sleep(_POLL_SEC)
    except BaseException:
        _leave(ticket)
        raise
    try:
        yield want
    finally:
        _release(want)


def status() -> dict:
    with _lock:
        return {
            "max_containers": limit(),
            "in_use": _in_use,
            "waiting": len(_queue),
            "min_free_memory_mb": settings.min_free_memory_mb,
            "available_memory_mb": available_memory_mb(),
            "start_gap_sec": settings.container_start_gap_sec,
        }


def _reset_for_tests() -> None:
    global _in_use, _last_start
    with _lock:
        _queue.clear()
        _in_use = 0
        _last_start = 0.0
