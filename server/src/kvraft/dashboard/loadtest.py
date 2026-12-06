"""A bounded, admin-only load generator for live demos.

It writes and reads keys under the reserved `loadtest:` prefix using its own
client sessions, so a demo never touches real data. Duration, concurrency
and key space are capped server-side; only one run can be active at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

MAX_DURATION = 60
MAX_WORKERS = 32
KEY_SPACE = 500
VALUE = b"x" * 64


class _Client(Protocol):
    async def get(self, key: str) -> bytes | None: ...
    async def put(self, key: str, value: bytes) -> bytes | None: ...
    async def close(self) -> None: ...


ClientFactory = Callable[[], _Client]


def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return s[min(len(s) - 1, int(p * len(s)))]


@dataclass
class LoadTest:
    make_client: ClientFactory | None
    on_event: Callable[[str, str], None] = lambda kind, text: None
    running: bool = False
    started_at: float = 0.0
    duration: int = 0
    workers: int = 0
    write_ratio: float = 0.5
    ops: int = 0
    errors: int = 0
    _lat: list[float] = field(default_factory=list)
    last: dict[str, Any] | None = None
    _task: asyncio.Task[None] | None = None

    @property
    def available(self) -> bool:
        return self.make_client is not None

    def state(self) -> dict[str, Any]:
        now = time.monotonic()
        elapsed = (now - self.started_at) if self.running else 0.0
        recent = self._lat[-2000:]
        return {
            "available": self.available,
            "running": self.running,
            "elapsed": round(elapsed, 1),
            "duration": self.duration,
            "workers": self.workers,
            "ops": self.ops,
            "errors": self.errors,
            "opsPerSec": round(self.ops / elapsed) if elapsed > 0.5 else 0,
            "p50Ms": round(_pct(recent, 0.5) * 1000, 1),
            "p99Ms": round(_pct(recent, 0.99) * 1000, 1),
            "last": self.last,
        }

    def start(self, duration: int, workers: int, write_ratio: float) -> None:
        if self.make_client is None:
            raise RuntimeError("load testing is not available")
        if self.running:
            raise RuntimeError("a load test is already running")
        if not (1 <= duration <= MAX_DURATION and 1 <= workers <= MAX_WORKERS and 0 <= write_ratio <= 1):
            raise ValueError("invalid load test parameters")
        self.running, self.started_at = True, time.monotonic()
        self.duration, self.workers, self.write_ratio = duration, workers, write_ratio
        self.ops, self.errors, self._lat = 0, 0, []
        self.on_event("load", f"Load test started: {workers} clients for {duration}s")
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        assert self.make_client is not None
        clients = [self.make_client() for _ in range(self.workers)]
        deadline = self.started_at + self.duration
        try:
            await asyncio.gather(*(self._worker(c, deadline) for c in clients))
        finally:
            for c in clients:
                with contextlib.suppress(Exception):
                    await c.close()
            elapsed = max(0.001, time.monotonic() - self.started_at)
            self.last = {
                "ops": self.ops,
                "errors": self.errors,
                "opsPerSec": round(self.ops / elapsed),
                "p50Ms": round(_pct(self._lat, 0.5) * 1000, 1),
                "p99Ms": round(_pct(self._lat, 0.99) * 1000, 1),
                "workers": self.workers,
                "seconds": round(elapsed, 1),
            }
            self.running = False
            self.on_event(
                "load",
                f"Load test finished: {self.last['opsPerSec']:,} ops/s, p99 {self.last['p99Ms']} ms",
            )

    async def _worker(self, client: _Client, deadline: float) -> None:
        rng = random.Random()  # noqa: S311  # nosec B311
        while time.monotonic() < deadline:
            key = f"loadtest:{rng.randrange(KEY_SPACE):04d}"
            t0 = time.perf_counter()
            try:
                if rng.random() < self.write_ratio:
                    await client.put(key, VALUE)
                else:
                    await client.get(key)
            except Exception:  # noqa: BLE001
                self.errors += 1
                await asyncio.sleep(0.05)
                continue
            self._lat.append(time.perf_counter() - t0)
            if len(self._lat) > 200_000:
                del self._lat[:100_000]
            self.ops += 1
            await asyncio.sleep(0)  # always yield, so the dashboard stays responsive
