"""Polls every node's Status once a second and keeps a sanitized snapshot
(plus an event history) for the dashboard. Node network addresses are never
included: the browser only ever sees node ids."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from kvraft.v1 import kvraft_pb2 as pb

log = logging.getLogger(__name__)

StatusFn = Callable[[str], Awaitable[pb.StatusResponse]]
ProbeFn = Callable[[], Awaitable[object]]


@dataclass
class ClusterPoller:
    addresses: list[str]
    status: StatusFn
    interval: float = 1.0
    history_points: int = 90
    probe: ProbeFn | None = None  # a linearizable read, timed each tick
    extra: Callable[[], dict[str, Any]] | None = None  # merged into every snapshot
    snapshot: dict[str, Any] = field(default_factory=dict)
    version: int = 0
    events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=60))
    _rates: deque[dict[str, float]] = field(default_factory=lambda: deque(maxlen=90))
    _latency: deque[dict[str, float]] = field(default_factory=lambda: deque(maxlen=90))
    _started: float = field(default_factory=time.time)
    elections: int = 0
    _prev_commit: tuple[float, int] | None = None
    _prev: dict[str, dict[str, Any]] = field(default_factory=dict)
    _task: asyncio.Task[None] | None = None
    _changed: asyncio.Event = field(default_factory=asyncio.Event)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def address_of(self, node_id: str) -> str | None:
        for i, addr in enumerate(self.addresses):
            n = self._prev.get(str(i))
            if n and n.get("id") == node_id:
                return addr
        return None

    def add_event(self, kind: str, text: str) -> None:
        self.events.appendleft({"t": time.time(), "kind": kind, "text": text})

    async def _probe_ms(self) -> float | None:
        if self.probe is None:
            return None
        t0 = time.perf_counter()
        try:
            await asyncio.wait_for(self.probe(), 2.0)
        except Exception:  # noqa: BLE001
            return None
        return (time.perf_counter() - t0) * 1000

    async def wait_changed(self, max_wait: float) -> None:
        ev = self._changed
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(ev.wait(), max_wait)

    async def _one(self, addr: str) -> dict[str, Any] | None:
        try:
            s = await self.status(addr)
        except Exception:  # noqa: BLE001 - unreachable node
            return None
        return {
            "id": s.node_id,
            "role": s.role,
            "term": s.term,
            "leaderId": s.leader_id or None,
            "commitIndex": s.commit_index,
            "lastApplied": s.last_applied,
            "lastLogIndex": s.last_log_index,
            "snapshotIndex": s.snapshot_index,
            "keyCount": s.key_count,
            "up": True,
        }

    async def poll_once(self) -> None:
        results, probe_ms = await asyncio.gather(
            asyncio.gather(*(self._one(a) for a in self.addresses)), self._probe_ms()
        )
        now = time.time()
        nodes: list[dict[str, Any]] = []
        for i, r in enumerate(results):
            if r is None:
                prev = self._prev.get(str(i))
                nid = prev["id"] if prev else f"node {i + 1}"
                r = {**(prev or {}), "id": nid, "role": "unreachable", "up": False}
            self._prev[str(i)] = r
            nodes.append(r)

        leaders = [n for n in nodes if n["up"] and n["role"] == "leader"]
        leader = max(leaders, key=lambda n: n["term"]) if leaders else None
        term = max((n.get("term", 0) for n in nodes if n["up"]), default=0)
        up = sum(1 for n in nodes if n["up"])
        healthy = leader is not None and up * 2 > len(nodes)

        rate = 0.0
        if leader is not None:
            if self._prev_commit is not None:
                t0, c0 = self._prev_commit
                if now > t0 and leader["commitIndex"] >= c0:
                    rate = (leader["commitIndex"] - c0) / (now - t0)
            self._prev_commit = (now, leader["commitIndex"])
        self._rates.append({"t": round(now, 1), "rate": round(rate, 1)})
        if probe_ms is not None:
            self._latency.append({"t": round(now, 1), "ms": round(probe_ms, 2)})
        self._record_events(nodes, leader, now)

        self.snapshot = {
            "ts": now,
            "term": term,
            "leaderId": leader["id"] if leader else None,
            "healthy": healthy,
            "nodesUp": up,
            "nodesTotal": len(nodes),
            "commitRate": round(rate, 1),
            "rateHistory": list(self._rates),
            "nodes": sorted(nodes, key=lambda n: n["id"]),
            "events": list(self.events),
            "readLatencyMs": round(probe_ms, 2) if probe_ms is not None else None,
            "latencyHistory": list(self._latency),
            "elections": self.elections,
            "uptime": round(now - self._started),
        }
        if self.extra is not None:
            self.snapshot["loadTest"] = self.extra()
        self.version += 1
        self._changed.set()
        self._changed = asyncio.Event()

    def _record_events(self, nodes: list[dict[str, Any]], leader: dict[str, Any] | None, now: float) -> None:
        last = self.snapshot
        if not last:
            return
        prev_by_id = {n["id"]: n for n in last.get("nodes", [])}
        for n in nodes:
            p = prev_by_id.get(n["id"])
            if p and p["up"] and not n["up"]:
                self.events.appendleft({"t": now, "kind": "down", "text": f"{n['id']} stopped responding"})
            elif p and not p["up"] and n["up"]:
                self.events.appendleft({"t": now, "kind": "up", "text": f"{n['id']} is back"})
        new_leader = leader["id"] if leader else None
        if new_leader != last.get("leaderId"):
            if leader is not None:
                self.elections += 1
                self.events.appendleft(
                    {
                        "t": now,
                        "kind": "leader",
                        "text": f"{new_leader} elected leader for term {leader['term']}",
                    }
                )
            else:
                self.events.appendleft(
                    {"t": now, "kind": "noleader", "text": "No leader: election in progress"}
                )

    async def _run(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception:
                log.exception("cluster poll failed")
            await asyncio.sleep(self.interval)
