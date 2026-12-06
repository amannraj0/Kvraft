"""In-process cluster simulator with fault injection.

The network serializes every message to bytes and back (so no object is ever
shared between nodes), and can drop, delay, reorder and partition traffic.
Nodes can be crashed (losing un-fsync'ed state) and restarted from their
storage.
"""

from __future__ import annotations

import asyncio
import itertools
import random
import time

from kvraft.raft import NotLeaderError, RaftConfig, RaftNode, Role
from kvraft.service import KVService, Limits
from kvraft.simulation import SimNetwork, SimTransport
from kvraft.state_machine import KVStateMachine
from kvraft.storage import FileStorage, MemoryStorage, Storage
from kvraft.v1 import kvraft_pb2 as pb

FAST = RaftConfig(
    election_timeout_min=0.15,
    election_timeout_max=0.30,
    heartbeat_interval=0.03,
    rpc_timeout=0.25,
    max_entries_per_append=64,
    snapshot_threshold=10_000,
)


class _Handle(Storage):
    """Per-incarnation view of a node's durable storage: once the node that
    opened it is stopped, any write through it fails loudly."""

    def __init__(self, inner: Storage) -> None:
        self.inner, self.closed = inner, False

    def _w(self) -> Storage:
        if self.closed:
            raise RuntimeError("write after close: a stopped node touched storage")
        return self.inner

    def load(self):  # type: ignore[no-untyped-def]
        return self.inner.load()

    def save_meta(self, term: int, voted_for: str | None) -> None:
        self._w().save_meta(term, voted_for)

    def append(self, first_index: int, entries: list) -> None:  # type: ignore[type-arg]
        self._w().append(first_index, entries)

    def truncate_from(self, index: int) -> None:
        self._w().truncate_from(index)

    def save_snapshot(self, snapshot, remaining_first, remaining) -> None:  # type: ignore[no-untyped-def]
        self._w().save_snapshot(snapshot, remaining_first, remaining)

    def close(self) -> None:
        self.closed = True
        self.inner.close()


class Cluster:
    def __init__(
        self, n: int, seed: int = 0, config: RaftConfig | None = None, data_dir: str | None = None
    ) -> None:
        self.rng = random.Random(seed)
        self.ids = [f"node-{i}" for i in range(1, n + 1)]
        self.cfg = config or FAST
        self.net = SimNetwork(self.rng)
        self.data_dir = data_dir
        self.storages: dict[str, Storage] = {i: self._new_storage(i) for i in self.ids}
        self.incarnations: list[RaftNode] = []

    def _new_storage(self, nid: str) -> Storage:
        if self.data_dir:
            return FileStorage(f"{self.data_dir}/{nid}", fsync=False)
        return MemoryStorage()

    def node(self, nid: str) -> RaftNode:
        n = self.net.nodes.get(nid)
        assert n is not None, f"{nid} is down"
        return n

    def up(self) -> list[RaftNode]:
        return [n for n in self.net.nodes.values() if n is not None]

    async def start_node(self, nid: str) -> None:
        if self.data_dir:
            self.storages[nid] = self._new_storage(nid)  # re-open files, like a real restart
        node = RaftNode(
            nid,
            [p for p in self.ids if p != nid],
            SimTransport(self.net, nid),
            _Handle(self.storages[nid]),
            KVStateMachine(),
            self.cfg,
            rng=random.Random(self.rng.random()),
        )
        self.net.nodes[nid] = node
        self.incarnations.append(node)
        await node.start()

    async def start(self) -> None:
        for nid in self.ids:
            await self.start_node(nid)

    async def crash(self, nid: str) -> None:
        node = self.net.nodes.get(nid)
        if node is not None:
            self.net.nodes[nid] = None
            await node.stop(flush=False)

    async def restart(self, nid: str) -> None:
        await self.crash(nid)
        await self.start_node(nid)

    async def shutdown(self) -> None:
        for nid in self.ids:
            await self.crash(nid)
        crashed = sum(n.crashed_tasks for n in self.incarnations)
        assert crashed == 0, f"{crashed} background task(s) crashed - see log"

    def leaders(self) -> list[RaftNode]:
        return [n for n in self.up() if n.role is Role.LEADER]

    async def wait_leader(self, timeout: float = 5.0, among: list[str] | None = None) -> RaftNode:
        """Wait until exactly one node in `among` believes it leads the highest term."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            cands = [n for n in self.leaders() if among is None or n.id in among]
            if cands:
                best = max(cands, key=lambda n: n.current_term)
                if sum(1 for n in cands if n.current_term == best.current_term) == 1:
                    return best
            await asyncio.sleep(0.02)
        raise AssertionError("no leader elected")

    def check_one_leader_per_term(self) -> None:
        by_term: dict[int, set[str]] = {}
        for n in self.up():
            if n.role is Role.LEADER:
                by_term.setdefault(n.current_term, set()).add(n.id)
        for term, ids in by_term.items():
            assert len(ids) == 1, f"term {term} has leaders {ids}"

    def check_logs_agree(self) -> None:
        """State Machine Safety: committed prefixes are identical everywhere."""
        nodes = self.up()
        for a, b in itertools.combinations(nodes, 2):
            upto = min(a.commit_index, b.commit_index)
            lo = max(a.snap_index, b.snap_index) + 1
            for i in range(lo, upto + 1):
                assert a._entry(i) == b._entry(i), f"{a.id} and {b.id} differ at committed index {i}"

    async def wait_converged(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            nodes = self.up()
            leader = next((n for n in nodes if n.role is Role.LEADER), None)
            if leader and all(n.last_applied == leader.commit_index == leader.last_index for n in nodes):
                return
            await asyncio.sleep(0.02)
        detail = [(n.status(), n.next_index, n.match_index, n.crashed_tasks) for n in self.up()]
        raise AssertionError(f"cluster did not converge: {detail}")


class SimClient:
    """A well-behaved client: finds the leader, retries with the same
    sequence number on failure (so retries are deduplicated)."""

    _ids = itertools.count(1)

    def __init__(self, cluster: Cluster, timeout: float = 1.0, sticky: bool = True) -> None:
        self.cluster = cluster
        self.sticky = sticky  # False: pick a random leader-looking node each time
        self.client_id = f"client-{next(self._ids)}"
        self.seq = 0
        self.timeout = timeout
        self.preferred: str | None = None

    def _candidates(self) -> list[RaftNode]:
        nodes = self.cluster.up()
        self.cluster.rng.shuffle(nodes)
        if self.sticky:
            nodes.sort(key=lambda n: n.id != self.preferred)
        return nodes

    async def _call(self, fn_name: str, req: object, attempts: int = 50) -> object:
        last: Exception | None = None
        for _ in range(attempts):
            for node in self._candidates():
                if node.role is not Role.LEADER:
                    continue
                svc = KVService(node, Limits(request_timeout=self.timeout))
                try:
                    resp = await getattr(svc, fn_name)(req)
                    self.preferred = node.id
                    return resp
                except (NotLeaderError, TimeoutError) as e:
                    last = e
            await asyncio.sleep(0.03)
        raise TimeoutError(f"{fn_name} failed after retries: {last}")

    def _next(self) -> tuple[str, int]:
        self.seq += 1
        return self.client_id, self.seq

    async def put(self, key: str, value: bytes) -> pb.PutResponse:
        cid, seq = self._next()
        return await self._call("put", pb.PutRequest(client_id=cid, sequence=seq, key=key, value=value))  # type: ignore[return-value]

    async def get(self, key: str) -> bytes | None:
        r = await self._call("get", pb.GetRequest(key=key))
        assert isinstance(r, pb.GetResponse)
        return r.value if r.found else None

    async def cas(self, key: str, expected: bytes | None, new: bytes) -> bool:
        cid, seq = self._next()
        r = await self._call(
            "compare_and_swap",
            pb.CompareAndSwapRequest(
                client_id=cid,
                sequence=seq,
                key=key,
                expected_present=expected is not None,
                expected=expected or b"",
                new_value=new,
            ),
        )
        assert isinstance(r, pb.CompareAndSwapResponse)
        return r.swapped
