"""Raft consensus core.

Implements the algorithm from "In Search of an Understandable Consensus
Algorithm" (Ongaro & Ousterhout, 2014) plus the production extensions from
Ongaro's PhD thesis that real systems (etcd, Consul, TiKV) rely on:

* leader election with randomized timeouts
* log replication with accelerated conflict backtracking
* **pre-vote** (thesis 9.6) so a rejoining partitioned node can't force
  needless elections
* **check-quorum**: a leader that loses contact with a majority steps down
* **ReadIndex** linearizable reads (thesis 6.4) that don't write to the log,
  with confirmation rounds shared between concurrent reads
* **group commit**: proposals arriving in the same event-loop turn are
  written and fsync'ed as one batch
* log compaction with snapshots and InstallSnapshot

Concurrency model: everything runs on one asyncio event loop. RPC handlers
are synchronous (they never await), so each handler runs atomically with
respect to every other piece of Raft state. That removes a whole class of
race conditions without any locks.

The core does not know about gRPC: it talks to peers through the small
`Transport` protocol, which lets the test suite run whole clusters in one
process over a simulated network that drops, delays, reorders and partitions
messages.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import random
from dataclasses import dataclass, field
from typing import Protocol

from kvraft.state_machine import KVStateMachine
from kvraft.storage import Entry, Snapshot, Storage
from kvraft.v1 import kvraft_pb2 as pb

log = logging.getLogger(__name__)


class Role(enum.Enum):
    FOLLOWER = "follower"
    CANDIDATE = "candidate"
    LEADER = "leader"


class NotLeaderError(Exception):
    """This node can't serve the request; `leader_id` is a hint (may be None).

    For writes, this error means the outcome is *unknown*: the entry may still
    commit. Clients must retry with the same (client_id, sequence) so the
    state machine's duplicate detection applies it at most once.
    """

    def __init__(self, leader_id: str | None) -> None:
        super().__init__(f"not leader (leader hint: {leader_id})")
        self.leader_id = leader_id


class Transport(Protocol):
    async def request_vote(self, peer: str, req: pb.RequestVoteRequest) -> pb.RequestVoteResponse: ...
    async def append_entries(self, peer: str, req: pb.AppendEntriesRequest) -> pb.AppendEntriesResponse: ...
    async def install_snapshot(
        self, peer: str, req: pb.InstallSnapshotRequest
    ) -> pb.InstallSnapshotResponse: ...


@dataclass(slots=True)
class RaftConfig:
    election_timeout_min: float = 0.30
    election_timeout_max: float = 0.60
    heartbeat_interval: float = 0.05
    rpc_timeout: float = 0.50
    max_entries_per_append: int = 512
    snapshot_threshold: int = 10_000  # applied entries between snapshots

    def validate(self) -> None:
        if not 0 < self.heartbeat_interval < self.election_timeout_min <= self.election_timeout_max:
            raise ValueError("need 0 < heartbeat_interval < election_timeout_min <= election_timeout_max")
        if self.max_entries_per_append < 1 or self.snapshot_threshold < 1:
            raise ValueError("max_entries_per_append and snapshot_threshold must be >= 1")


@dataclass(slots=True)
class _Counters:
    elections_started: int = 0
    leader_terms: int = 0
    proposals: int = 0
    snapshots_taken: int = 0
    snapshots_installed: int = 0
    read_rounds: int = 0


@dataclass(slots=True)
class _VoteTally:
    votes: set[str] = field(default_factory=set)
    done: bool = False


class RaftNode:
    def __init__(
        self,
        node_id: str,
        peers: list[str],
        transport: Transport,
        storage: Storage,
        state_machine: KVStateMachine,
        config: RaftConfig | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if node_id in peers:
            raise ValueError("peers must not include this node")
        self.id = node_id
        self.peers = list(peers)
        self.cluster_size = len(peers) + 1
        self.transport = transport
        self.storage = storage
        self.sm = state_machine
        self.cfg = config or RaftConfig()
        self.cfg.validate()
        self.rng = rng or random.Random()  # noqa: S311  # nosec B311
        self.counters = _Counters()
        self.crashed_tasks = 0

        # Persistent state
        self.current_term, self.voted_for, snap, entries = storage.load()
        self.snap_index = snap.last_index if snap else 0
        self.snap_term = snap.last_term if snap else 0
        self._snapshot = snap
        self.entries: list[Entry] = entries
        if snap:
            self.sm.restore(snap.data)

        # Volatile state
        self.role = Role.FOLLOWER
        self.leader_id: str | None = None
        self.commit_index = self.snap_index
        self.last_applied = self.snap_index

        # Leader state
        self.next_index: dict[str, int] = {}
        self.match_index: dict[str, int] = {}
        self._last_ack: dict[str, float] = {}
        self._persisted_index = self.last_index
        self._unflushed: list[Entry] = []
        self._flush_scheduled = False
        self._pending: dict[int, tuple[int, asyncio.Future[pb.CommandResult | None]]] = {}
        self._repl_events: dict[str, asyncio.Event] = {}
        self._read_waiters: list[tuple[int, asyncio.Future[int]]] = []
        self._read_round_running = False

        self._election_deadline = 0.0
        self._last_leader_contact = float("-inf")
        self._apply_event = asyncio.Event()
        self._progress = asyncio.Event()  # pulsed whenever commit/apply advances
        self._tasks: set[asyncio.Task[None]] = set()
        self._running = False

    # ================================================================ lifecycle

    async def start(self) -> None:
        self._running = True
        self._reset_election_timer()
        self._spawn(self._ticker())
        self._spawn(self._apply_loop())
        log.info(
            "%s started: term=%d log=[%d..%d]", self.id, self.current_term, self.snap_index, self.last_index
        )

    async def stop(self, flush: bool = True) -> None:
        """Stop the node. With flush=False this simulates a crash: entries
        not yet fsync'ed by group commit are lost, exactly as on power loss.

        After stop() returns, this object never touches storage or the
        network again, even if callers still hold references to it."""
        if flush:
            self._flush()
        self._running = False
        self.role = Role.FOLLOWER
        self._fail_pending()
        while self._tasks:
            for t in list(self._tasks):
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if flush:
            self._flush()
        self._unflushed.clear()
        self.storage.close()

    def _spawn(self, coro: object) -> None:
        if not self._running:
            coro.close()  # type: ignore[attr-defined]
            return
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("%s: background task crashed", self.id, exc_info=task.exception())
            self.crashed_tasks += 1

    @staticmethod
    def _now() -> float:
        return asyncio.get_running_loop().time()

    # ================================================================ log helpers

    @property
    def last_index(self) -> int:
        return self.snap_index + len(self.entries)

    @property
    def last_term(self) -> int:
        return self.entries[-1].term if self.entries else self.snap_term

    def term_at(self, index: int) -> int | None:
        if index == self.snap_index:
            return self.snap_term
        if index < self.snap_index or index > self.last_index:
            return None
        return self.entries[index - self.snap_index - 1].term

    def _entry(self, index: int) -> Entry:
        return self.entries[index - self.snap_index - 1]

    def _majority(self, count: int) -> bool:
        return count * 2 > self.cluster_size

    def _save_meta(self) -> None:
        self.storage.save_meta(self.current_term, self.voted_for)

    def _reset_election_timer(self) -> None:
        timeout = self.rng.uniform(self.cfg.election_timeout_min, self.cfg.election_timeout_max)
        self._election_deadline = self._now() + timeout

    # ================================================================ role changes

    def _become_follower(self, term: int, leader_id: str | None = None) -> None:
        if term > self.current_term:
            self.current_term = term
            self.voted_for = None
            self._save_meta()
            self.leader_id = None
        if self.role is Role.LEADER:
            log.info("%s stepping down in term %d", self.id, self.current_term)
            self._flush()
            self._fail_pending()
            for ev in self._repl_events.values():
                ev.set()  # wake replicators so they notice and exit
        self.role = Role.FOLLOWER
        if leader_id is not None:
            self.leader_id = leader_id

    def _become_leader(self) -> None:
        log.info("%s became leader for term %d", self.id, self.current_term)
        self.role = Role.LEADER
        self.leader_id = self.id
        self.counters.leader_terms += 1
        now = self._now()
        self._last_leader_contact = now
        self.next_index = {p: self.last_index + 1 for p in self.peers}
        self.match_index = {p: 0 for p in self.peers}
        self._last_ack = {p: now for p in self.peers}
        self._repl_events = {p: asyncio.Event() for p in self.peers}
        # A no-op from the new term lets us commit (and learn the commit
        # point of) entries from previous terms - Raft paper, section 8.
        self._append_local(Entry(self.current_term, b""))
        term = self.current_term
        for p in self.peers:
            self._spawn(self._replicate_loop(p, term))
        self._flush()

    def _fail_pending(self) -> None:
        hint = self.leader_id if self.leader_id != self.id else None
        for _, fut in self._pending.values():
            if not fut.done():
                fut.set_exception(NotLeaderError(hint))
        self._pending.clear()
        for _, read_fut in self._read_waiters:
            if not read_fut.done():
                read_fut.set_exception(NotLeaderError(hint))
        self._read_waiters.clear()

    # ================================================================ ticker / elections

    async def _ticker(self) -> None:
        tick = self.cfg.heartbeat_interval / 2
        while self._running:
            await asyncio.sleep(tick)
            now = self._now()
            if self.role is Role.LEADER:
                self._check_quorum(now)
            elif now >= self._election_deadline:
                self._start_pre_vote()

    def _check_quorum(self, now: float) -> None:
        fresh = 1 + sum(
            1 for p in self.peers if now - self._last_ack.get(p, 0.0) < self.cfg.election_timeout_max
        )
        if not self._majority(fresh):
            log.warning("%s lost contact with a majority; stepping down", self.id)
            self._become_follower(self.current_term)
            self.leader_id = None

    def _log_up_to_date(self, last_term: int, last_index: int) -> bool:
        return (last_term, last_index) >= (self.last_term, self.last_index)

    def _start_pre_vote(self) -> None:
        self._reset_election_timer()
        if self.role is Role.CANDIDATE:
            self.role = Role.FOLLOWER  # failed election: campaign again via pre-vote
        if not self.peers:
            self._start_election()
            return
        term = self.current_term
        req = pb.RequestVoteRequest(
            term=term + 1,
            candidate_id=self.id,
            last_log_index=self.last_index,
            last_log_term=self.last_term,
            pre_vote=True,
        )
        tally = _VoteTally({self.id})
        for p in self.peers:
            self._spawn(self._pre_vote(p, req, tally, term))

    async def _pre_vote(self, peer: str, req: pb.RequestVoteRequest, tally: _VoteTally, term: int) -> None:
        try:
            resp = await asyncio.wait_for(self.transport.request_vote(peer, req), self.cfg.rpc_timeout)
        except Exception:  # noqa: BLE001 - any transport failure is a missing vote
            return
        if resp.term > self.current_term:
            self._become_follower(resp.term)
            return
        if tally.done or self.current_term != term or self.role is not Role.FOLLOWER:
            return
        if resp.vote_granted:
            tally.votes.add(peer)
            if self._majority(len(tally.votes)):
                tally.done = True
                self._start_election()

    def _start_election(self) -> None:
        self.role = Role.CANDIDATE
        self.current_term += 1
        self.voted_for = self.id
        self.leader_id = None
        self._save_meta()
        self._reset_election_timer()
        self.counters.elections_started += 1
        log.info("%s starting election for term %d", self.id, self.current_term)
        if self._majority(1):
            self._become_leader()
            return
        req = pb.RequestVoteRequest(
            term=self.current_term,
            candidate_id=self.id,
            last_log_index=self.last_index,
            last_log_term=self.last_term,
        )
        tally = _VoteTally({self.id})
        for p in self.peers:
            self._spawn(self._request_vote(p, req, tally))

    async def _request_vote(self, peer: str, req: pb.RequestVoteRequest, tally: _VoteTally) -> None:
        try:
            resp = await asyncio.wait_for(self.transport.request_vote(peer, req), self.cfg.rpc_timeout)
        except Exception:  # noqa: BLE001
            return
        if resp.term > self.current_term:
            self._become_follower(resp.term)
            return
        if tally.done or self.role is not Role.CANDIDATE or self.current_term != req.term:
            return
        if resp.vote_granted:
            tally.votes.add(peer)
            if self._majority(len(tally.votes)):
                tally.done = True
                self._become_leader()

    # ================================================================ RPC handlers

    def handle_request_vote(self, req: pb.RequestVoteRequest) -> pb.RequestVoteResponse:
        up_to_date = self._log_up_to_date(req.last_log_term, req.last_log_index)
        if req.pre_vote:
            heard_recently = self.role is Role.LEADER or (
                self.leader_id is not None
                and self._now() - self._last_leader_contact < self.cfg.election_timeout_min
            )
            grant = req.term > self.current_term and up_to_date and not heard_recently
            return pb.RequestVoteResponse(term=self.current_term, vote_granted=grant)

        if req.term < self.current_term:
            return pb.RequestVoteResponse(term=self.current_term, vote_granted=False)
        if req.term > self.current_term:
            self._become_follower(req.term)
        grant = self.voted_for in (None, req.candidate_id) and up_to_date
        if grant:
            self.voted_for = req.candidate_id
            self._save_meta()
            self._reset_election_timer()
        return pb.RequestVoteResponse(term=self.current_term, vote_granted=grant)

    def _accept_leader(self, term: int, leader_id: str) -> None:
        if term > self.current_term or self.role is not Role.FOLLOWER:
            self._become_follower(term, leader_id)
        self.leader_id = leader_id
        self._last_leader_contact = self._now()
        self._reset_election_timer()

    def handle_append_entries(self, req: pb.AppendEntriesRequest) -> pb.AppendEntriesResponse:
        if req.term < self.current_term:
            return pb.AppendEntriesResponse(term=self.current_term, success=False)
        self._accept_leader(req.term, req.leader_id)

        prev, prev_term = req.prev_log_index, req.prev_log_term
        incoming = [Entry(e.term, e.command) for e in req.entries]

        if prev < self.snap_index:
            # Leader is sending entries we've already compacted (they are
            # committed, hence identical). Skip the overlap.
            skip = self.snap_index - prev
            if skip >= len(incoming):
                return pb.AppendEntriesResponse(
                    term=self.current_term, success=True, match_index=self.snap_index
                )
            incoming = incoming[skip:]
            prev, prev_term = self.snap_index, self.snap_term

        if prev > self.last_index:
            return pb.AppendEntriesResponse(
                term=self.current_term, success=False, conflict_index=self.last_index + 1, conflict_term=0
            )
        local_term = self.term_at(prev)
        if local_term != prev_term:
            assert local_term is not None
            first = prev
            while first - 1 > self.snap_index and self.term_at(first - 1) == local_term:
                first -= 1
            return pb.AppendEntriesResponse(
                term=self.current_term, success=False, conflict_index=first, conflict_term=local_term
            )

        for i, e in enumerate(incoming):
            idx = prev + 1 + i
            if idx <= self.last_index:
                if self.term_at(idx) == e.term:
                    continue  # already have it (e.g. duplicated/reordered RPC)
                if idx <= self.commit_index:
                    raise AssertionError(f"{self.id}: leader tried to overwrite committed entry {idx}")
                self._truncate_from(idx)
            new = incoming[i:]
            self.storage.append(idx, new)
            self.entries.extend(new)
            self._persisted_index = self.last_index
            break

        match = prev + len(incoming)
        if req.leader_commit > self.commit_index:
            new_commit = min(req.leader_commit, match)
            if new_commit > self.commit_index:
                self.commit_index = new_commit
                self._apply_event.set()
        return pb.AppendEntriesResponse(term=self.current_term, success=True, match_index=match)

    def handle_install_snapshot(self, req: pb.InstallSnapshotRequest) -> pb.InstallSnapshotResponse:
        if req.term < self.current_term:
            return pb.InstallSnapshotResponse(term=self.current_term)
        self._accept_leader(req.term, req.leader_id)
        idx, term = req.last_included_index, req.last_included_term
        if idx <= self.snap_index:
            return pb.InstallSnapshotResponse(term=self.current_term)

        # Keep the suffix of our log if it agrees with the snapshot's last entry.
        remaining = self.entries[idx - self.snap_index :] if self.term_at(idx) == term else []
        snap = Snapshot(idx, term, bytes(req.data))
        self._flush()
        self.storage.save_snapshot(snap, idx + 1, remaining)
        self.entries = list(remaining)
        self.snap_index, self.snap_term, self._snapshot = idx, term, snap
        self._persisted_index = self.last_index
        if idx > self.last_applied:
            self.sm.restore(snap.data)
            self.last_applied = idx
        self.commit_index = max(self.commit_index, idx)
        self.counters.snapshots_installed += 1
        self._pulse_progress()
        log.info("%s installed snapshot at index %d", self.id, idx)
        return pb.InstallSnapshotResponse(term=self.current_term)

    def _truncate_from(self, index: int) -> None:
        self.storage.truncate_from(index)
        del self.entries[index - self.snap_index - 1 :]
        self._persisted_index = min(self._persisted_index, self.last_index)

    # ================================================================ leader: writes

    def _append_local(self, entry: Entry) -> int:
        self.entries.append(entry)
        self._unflushed.append(entry)
        if not self._flush_scheduled:
            self._flush_scheduled = True
            asyncio.get_running_loop().call_soon(self._flush)
        return self.last_index

    def _flush(self) -> None:
        """Group commit: persist every entry appended since the last flush."""
        self._flush_scheduled = False
        if not self._unflushed or not self._running:
            return
        batch, self._unflushed = self._unflushed, []
        first = self.last_index - len(batch) + 1
        self.storage.append(first, batch)
        self._persisted_index = self.last_index
        if self.role is Role.LEADER:
            for ev in self._repl_events.values():
                ev.set()
            self._advance_commit()

    async def propose(self, command: bytes) -> pb.CommandResult | None:
        """Replicate `command` and return its state-machine result once applied."""
        if self.role is not Role.LEADER or not self._running:
            raise NotLeaderError(self.leader_id)
        self.counters.proposals += 1
        index = self._append_local(Entry(self.current_term, command))
        fut: asyncio.Future[pb.CommandResult | None] = asyncio.get_running_loop().create_future()
        self._pending[index] = (self.current_term, fut)
        return await fut

    def _advance_commit(self) -> None:
        for n in range(self.last_index, self.commit_index, -1):
            if self.term_at(n) != self.current_term:
                break  # only commit current-term entries by counting (paper, 5.4.2)
            count = (1 if self._persisted_index >= n else 0) + sum(
                1 for p in self.peers if self.match_index.get(p, 0) >= n
            )
            if self._majority(count):
                self.commit_index = n
                self._apply_event.set()
                self._pulse_progress()
                return

    async def _replicate_loop(self, peer: str, term: int) -> None:
        event = self._repl_events[peer]
        while self._running and self.role is Role.LEADER and self.current_term == term:
            try:
                await asyncio.wait_for(event.wait(), self.cfg.heartbeat_interval)
            except TimeoutError:
                pass
            event.clear()
            if self.role is not Role.LEADER or self.current_term != term:
                return
            await self._send_to_peer(peer, term)

    async def _send_to_peer(self, peer: str, term: int) -> None:
        next_idx = self.next_index[peer]
        if next_idx <= self.snap_index:
            await self._send_snapshot(peer, term)
            return
        prev = next_idx - 1
        prev_term = self.term_at(prev)
        assert prev_term is not None
        end = min(self.last_index, prev + self.cfg.max_entries_per_append)
        req = pb.AppendEntriesRequest(
            term=term,
            leader_id=self.id,
            prev_log_index=prev,
            prev_log_term=prev_term,
            leader_commit=self.commit_index,
        )
        for i in range(prev + 1, end + 1):
            e = self._entry(i)
            req.entries.add(term=e.term, command=e.command)
        try:
            resp = await asyncio.wait_for(self.transport.append_entries(peer, req), self.cfg.rpc_timeout)
        except Exception:  # noqa: BLE001 - peer unreachable; retry on next heartbeat
            return
        if resp.term > self.current_term:
            self._become_follower(resp.term)
            return
        if self.role is not Role.LEADER or self.current_term != term:
            return
        self._last_ack[peer] = self._now()
        if resp.success:
            if resp.match_index > self.match_index[peer]:
                self.match_index[peer] = resp.match_index
            self.next_index[peer] = max(self.next_index[peer], self.match_index[peer] + 1)
            self._advance_commit()
            if self.next_index[peer] <= self.last_index:
                self._repl_events[peer].set()
        else:
            self.next_index[peer] = self._backtrack(resp, peer)
            self._repl_events[peer].set()

    def _backtrack(self, resp: pb.AppendEntriesResponse, peer: str) -> int:
        nxt = resp.conflict_index
        if resp.conflict_term:
            # If we have entries from the conflicting term, skip to just after
            # our last one; otherwise skip the follower's whole term.
            for i in range(self.last_index, self.snap_index, -1):
                t = self.term_at(i)
                if t == resp.conflict_term:
                    nxt = i + 1
                    break
                if t is not None and t < resp.conflict_term:
                    break
        return max(self.match_index[peer] + 1, min(max(nxt, 1), self.last_index + 1))

    async def _send_snapshot(self, peer: str, term: int) -> None:
        snap = self._snapshot
        assert snap is not None
        req = pb.InstallSnapshotRequest(
            term=term,
            leader_id=self.id,
            last_included_index=snap.last_index,
            last_included_term=snap.last_term,
            data=snap.data,
        )
        try:
            resp = await asyncio.wait_for(
                self.transport.install_snapshot(peer, req), self.cfg.rpc_timeout * 4
            )
        except Exception:  # noqa: BLE001
            return
        if resp.term > self.current_term:
            self._become_follower(resp.term)
            return
        if self.role is not Role.LEADER or self.current_term != term:
            return
        self._last_ack[peer] = self._now()
        self.match_index[peer] = max(self.match_index[peer], snap.last_index)
        self.next_index[peer] = self.match_index[peer] + 1
        self._advance_commit()
        self._repl_events[peer].set()

    # ================================================================ leader: reads

    async def read_barrier(self) -> None:
        """Block until a read of local state would be linearizable (ReadIndex).

        1. The leader must have committed an entry from its current term, so
           its commit index is at least as new as any previously
           acknowledged write.
        2. Record read_index = commit_index.
        3. Confirm we are still leader by hearing from a majority *after*
           step 2 (rounds are shared between concurrent reads).
        4. Wait until the state machine has applied read_index.
        """
        if self.role is not Role.LEADER or not self._running:
            raise NotLeaderError(self.leader_id)
        term = self.current_term
        while self.term_at(self.commit_index) != term:
            await self._wait_progress()
            if self.role is not Role.LEADER or self.current_term != term:
                raise NotLeaderError(self.leader_id)

        fut: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._read_waiters.append((self.commit_index, fut))
        if not self._read_round_running:
            self._spawn(self._run_read_rounds(term))
        read_index = await fut

        while self.last_applied < read_index:
            await self._wait_progress()
            if self.role is not Role.LEADER or self.current_term != term:
                raise NotLeaderError(self.leader_id)

    async def _run_read_rounds(self, term: int) -> None:
        self._read_round_running = True
        try:
            while self._read_waiters and self.role is Role.LEADER and self.current_term == term:
                waiters, self._read_waiters = self._read_waiters, []
                self.counters.read_rounds += 1
                ok = await self._confirm_leadership(term)
                for read_index, fut in waiters:
                    if fut.done():
                        continue
                    if ok:
                        fut.set_result(read_index)
                    else:
                        fut.set_exception(NotLeaderError(None))
        finally:
            self._read_round_running = False
            if self.role is not Role.LEADER or self.current_term != term:
                self._fail_pending()

    async def _confirm_leadership(self, term: int) -> bool:
        if self._majority(1):
            return True
        req = pb.AppendEntriesRequest(
            term=term, leader_id=self.id, prev_log_index=0, prev_log_term=0, leader_commit=self.commit_index
        )

        async def ask(peer: str) -> tuple[str, pb.AppendEntriesResponse | None]:
            try:
                return peer, await asyncio.wait_for(
                    self.transport.append_entries(peer, req), self.cfg.rpc_timeout
                )
            except Exception:  # noqa: BLE001
                return peer, None

        acks = 1
        calls = [asyncio.ensure_future(ask(p)) for p in self.peers]
        try:
            for fut in asyncio.as_completed(calls):
                peer, resp = await fut
                if resp is None:
                    continue
                if resp.term > self.current_term:
                    self._become_follower(resp.term)
                    return False
                if resp.term == term:
                    self._last_ack[peer] = self._now()
                    acks += 1
                    if self._majority(acks):
                        return self.role is Role.LEADER and self.current_term == term
            return False
        finally:
            for c in calls:
                c.cancel()

    # ================================================================ apply

    def _pulse_progress(self) -> None:
        self._progress.set()
        self._progress = asyncio.Event()

    async def _wait_progress(self) -> None:
        ev = self._progress
        try:
            await asyncio.wait_for(ev.wait(), self.cfg.heartbeat_interval)
        except TimeoutError:
            pass

    async def _apply_loop(self) -> None:
        while self._running:
            await self._apply_event.wait()
            self._apply_event.clear()
            while self.last_applied < self.commit_index:
                idx = self.last_applied + 1
                entry = self._entry(idx)
                result = self.sm.apply(idx, entry.command)
                self.last_applied = idx
                waiter = self._pending.pop(idx, None)
                if waiter is not None:
                    term, fut = waiter
                    if not fut.done():
                        if term == entry.term:
                            fut.set_result(result)
                        else:  # our proposal was overwritten by another leader's entry
                            fut.set_exception(NotLeaderError(self.leader_id))
            self._pulse_progress()
            self._maybe_snapshot()

    def _maybe_snapshot(self) -> None:
        if self.last_applied - self.snap_index < self.cfg.snapshot_threshold:
            return
        self._flush()
        idx = self.last_applied
        term = self.term_at(idx)
        assert term is not None
        snap = Snapshot(idx, term, self.sm.snapshot())
        remaining = self.entries[idx - self.snap_index :]
        self.storage.save_snapshot(snap, idx + 1, remaining)
        self.entries = remaining
        self.snap_index, self.snap_term, self._snapshot = idx, term, snap
        self.counters.snapshots_taken += 1
        log.info("%s took snapshot at index %d", self.id, idx)

    # ================================================================ introspection

    def status(self) -> dict[str, object]:
        return {
            "node_id": self.id,
            "role": self.role.value,
            "term": self.current_term,
            "leader_id": self.leader_id,
            "commit_index": self.commit_index,
            "last_applied": self.last_applied,
            "last_log_index": self.last_index,
            "snapshot_index": self.snap_index,
            "key_count": len(self.sm.data),
        }
