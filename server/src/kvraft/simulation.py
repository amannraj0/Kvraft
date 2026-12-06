"""In-process network simulator used by the test suite and the browser
playground. Every message is serialized to bytes and back (nodes never share
objects), and the network can drop, delay, reorder and partition traffic.
An optional `on_message` hook reports each RPC for visualization.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from dataclasses import dataclass, field

from kvraft.raft import RaftNode
from kvraft.v1 import kvraft_pb2 as pb

MessageHook = Callable[[str, str, str, str, float], None]  # (src, dst, kind, outcome, delay)


class NetError(ConnectionError):
    pass


@dataclass
class SimNetwork:
    rng: random.Random
    drop_rate: float = 0.0
    max_delay: float = 0.0
    nodes: dict[str, RaftNode | None] = field(default_factory=dict)
    groups: dict[str, int] = field(default_factory=dict)  # partition id per node
    min_delay: float = 0.0
    on_message: MessageHook | None = None

    def partition(self, *groups: list[str]) -> None:
        self.groups = {n: gi for gi, g in enumerate(groups) for n in g}

    def heal(self) -> None:
        self.groups = {}

    def connected(self, a: str, b: str) -> bool:
        return self.groups.get(a, -1) == self.groups.get(b, -1)

    def _report(self, src: str, dst: str, method: str, req: bytes, outcome: str, delay: float) -> None:
        if self.on_message is None:
            return
        kind = method
        if method == "append" and len(req) < 64:
            kind = "heartbeat" if not pb.AppendEntriesRequest.FromString(req).entries else "append"
        elif method == "vote" and pb.RequestVoteRequest.FromString(req).pre_vote:
            kind = "prevote"
        self.on_message(src, dst, kind, outcome, delay)

    async def call(self, src: str, dst: str, method: str, req: bytes) -> bytes:
        reachable = self.nodes.get(src) is not None and self.connected(src, dst)
        dropped = self.rng.random() < self.drop_rate
        delay = self.rng.uniform(self.min_delay, self.max_delay) if self.max_delay else 0.0
        self._report(src, dst, method, req, "lost" if not reachable or dropped else "sent", delay)
        if delay:
            await asyncio.sleep(delay)
        node = self.nodes.get(dst)
        if node is None or self.nodes.get(src) is None or not self.connected(src, dst):
            raise NetError(f"{src}->{dst} unreachable")
        if dropped:
            raise NetError("request dropped")
        if method == "vote":
            resp: bytes = node.handle_request_vote(pb.RequestVoteRequest.FromString(req)).SerializeToString()
        elif method == "append":
            resp = node.handle_append_entries(pb.AppendEntriesRequest.FromString(req)).SerializeToString()
        else:
            resp = node.handle_install_snapshot(pb.InstallSnapshotRequest.FromString(req)).SerializeToString()
        if self.max_delay:
            await asyncio.sleep(self.rng.uniform(0, self.max_delay))
        if self.rng.random() < self.drop_rate or not self.connected(src, dst):
            raise NetError("reply dropped")
        return resp


class SimTransport:
    def __init__(self, net: SimNetwork, src: str) -> None:
        self.net, self.src = net, src

    async def request_vote(self, peer: str, req: pb.RequestVoteRequest) -> pb.RequestVoteResponse:
        raw = await self.net.call(self.src, peer, "vote", req.SerializeToString())
        return pb.RequestVoteResponse.FromString(raw)

    async def append_entries(self, peer: str, req: pb.AppendEntriesRequest) -> pb.AppendEntriesResponse:
        raw = await self.net.call(self.src, peer, "append", req.SerializeToString())
        return pb.AppendEntriesResponse.FromString(raw)

    async def install_snapshot(self, peer: str, req: pb.InstallSnapshotRequest) -> pb.InstallSnapshotResponse:
        raw = await self.net.call(self.src, peer, "snap", req.SerializeToString())
        return pb.InstallSnapshotResponse.FromString(raw)
