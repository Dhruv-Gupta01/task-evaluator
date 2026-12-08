"""One limit on how many task containers run at once, across the whole backend.

Every Harbor job, every Tier 0 probe container and every image build takes slots here before it
starts and gives them back when it ends, so stages can be started freely (by the UI or a batch
driver) and the machine still never runs more than MAX_CONTAINERS at a time. Three guards:

- the count: what the page saved (`set_limit`, kept in storage/settings.json so it survives a restart), else
  `settings.max_containers`; 1 keeps the old one-at-a-time behaviour. Oracle runs, Tier 0 probes and agent
  trials all spread over this one number;
- free memory: a container starts only when /proc/meminfo's MemAvailable is at least
  `settings.min_free_memory_mb` (Linux only; elsewhere, e.g. Docker Desktop's VM, it is not
  checked). When nothing else holds a slot the start goes ahead anyway, since waiting could
  never free memory that this backend does not hold;
- a gap of `settings.container_start_gap_sec` after the previous start while other containers
  are running, because simultaneous starts caused EnvironmentStartTimeoutError.

Waiters are served first come, first served, so a stage that needs every slot (the CPU-load
Oracle) is not starved by a stream of single-slot requests. The one exception: work started with
`PRIORITY` set (the Oracle, which every later stage waits for) goes ahead of waiters without it. Works from asyncio code (`slots`)
and from worker threads (`slots_blocking`), sharing one state. Never nest two acquisitions in one
flow of work: the inner one could wait for a slot the outer one holds.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import threading
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from app.config import get_settings

settings = get_settings()

_POLL_SEC = 1.0

MAX_LIMIT = 16
# Set to True in a task (copied into its child tasks and threads) to be served before other waiters.
PRIORITY: contextvars.ContextVar[bool] = contextvars.ContextVar("container_slot_priority", default=False)

_lock = threading.Lock()
_queue: deque[int] = deque()
_priority: set[int] = set()
_tickets = itertools.count(1)
_in_use = 0
_last_start = 0.0


def _saved_path() -> Path:
    return settings.storage_dir / "settings.json"


def saved_limit() -> int | None:
    """The number saved from the page, or None when it was never set there."""
    try:
        value = json.loads(_saved_path().read_text()).get("max_containers")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, int) and 1 <= value <= MAX_LIMIT else None


_saved: list[int | None] = []  # read once, then kept in step by set_limit


def limit() -> int:
    if not _saved:
        _saved.append(saved_limit())
    return max(1, int(_saved[0] or settings.max_containers or 1))


def set_limit(n: int) -> int:
    """Save a new limit. Work already running keeps its slots; new starts use the new number."""
    if not 1 <= n <= MAX_LIMIT:
        raise ValueError(f"the number of containers must be between 1 and {MAX_LIMIT}")
    path = _saved_path()
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        doc = {}
    doc = doc if isinstance(doc, dict) else {}
    doc["max_containers"] = n
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2))
    _saved[:] = [n]
    return n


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
        _priority.discard(_queue.popleft())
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
        if PRIORITY.get():
            # after the other priority waiters, before everyone else
            at = next((i for i, t in enumerate(_queue) if t not in _priority), len(_queue))
            _queue.insert(at, ticket)
            _priority.add(ticket)
        else:
            _queue.append(ticket)
    return ticket


def _leave(ticket: int) -> None:
    with _lock:
        _priority.discard(ticket)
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
            "saved": _saved[0] if _saved else saved_limit(),
            "env_default": settings.max_containers,
            "max_allowed": MAX_LIMIT,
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
        _priority.clear()
        _saved[:] = [None]
        _in_use = 0
        _last_start = 0.0
