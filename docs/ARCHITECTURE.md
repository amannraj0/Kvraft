# Architecture

## Components

| Module | Responsibility |
|---|---|
| `raft.py` | The consensus algorithm. Knows nothing about gRPC, files or KV semantics. |
| `storage.py` | Durable term/vote, the write-ahead log and snapshots. |
| `state_machine.py` | The deterministic KV map plus the exactly-once session table. |
| `service.py` | Client operations: validation, building commands, waiting for results. |
| `grpc_server.py` | gRPC servicers (Raft + KV) and the outgoing peer transport. |
| `security.py` | Identity from mTLS certificates, RBAC policy, rate limiting. |

## Concurrency model

One asyncio event loop per node. The three Raft RPC handlers (`handle_request_vote`, `handle_append_entries`, `handle_install_snapshot`) are plain synchronous functions. Because they never `await`, each runs to completion without interleaving with anything else on the loop, so Raft state needs no locks.

The long-running work happens in background tasks:

- `_ticker` checks election deadlines (followers) and check-quorum (leaders).
- `_replicate_loop` runs once per peer while leader. It keeps one AppendEntries or InstallSnapshot RPC in flight, woken by new entries or the heartbeat interval.
- `_apply_loop` applies committed entries to the state machine, resolves waiting proposals and takes snapshots.
- `_run_read_rounds` performs ReadIndex leadership confirmations, sharing one round among all reads waiting at that moment.

Stopping a node cancels every task, flushes or drops pending writes, and closes storage. After that, a stray reference to the old node object cannot write to disk. The chaos tests found a real bug here (see [TESTING.md](TESTING.md)).

## Write path

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Leader
    participant F as Followers (x2)
    C->>L: Put(client_id, seq, key, value)
    L->>L: append to in-memory log (call_soon -> group-commit flush + fsync)
    L->>F: AppendEntries(prev_index, prev_term, entries, leader_commit)
    F->>F: consistency check, truncate conflicts, append + fsync
    F-->>L: success, match_index
    L->>L: majority has index N and term(N) == current term -> commit
    L->>L: apply to state machine (dedup by client_id/seq)
    L-->>C: PutResponse(previous value)
```

## Read path (ReadIndex)

1. The leader waits until it has committed an entry from its current term. It appends a no-op on election to make this quick.
2. `read_index = commit_index`.
3. The leader joins the next leadership-confirmation round: an empty AppendEntries to every peer. It needs a majority of responses in the *same term*.
4. It waits for `last_applied >= read_index`, then reads the local map.

A leader that has been partitioned away fails step 3, so it can never serve a stale value. `test_minority_leader_cannot_serve_stale_reads` checks this directly.

## Elections: pre-vote and check-quorum

- **Pre-vote:** when the election timer fires, a node first asks peers whether they *would* vote for it at `term + 1`. Peers say no if they've heard from a live leader within the minimum election timeout. Only after a majority of pre-votes does the node increase its term. A node returning from a partition therefore can't depose a healthy leader. `test_prevote_stops_rejoining_node_from_disrupting` covers this.
- **Check-quorum:** a leader that hasn't heard from a majority within the maximum election timeout steps down on its own.

## Log replication details

- **Fast backtracking.** A follower that rejects AppendEntries returns `conflict_term` and the first index it holds for that term. The leader then skips a whole term per round trip instead of one entry.
- **Commit rule.** The leader advances `commit_index` only for entries from its *current* term (paper §5.4.2, Figure 8). Earlier entries commit indirectly.
- **No truncation on match.** A follower only truncates its log when an entry *conflicts*. Duplicated or reordered RPCs can't erase entries that were already acknowledged.

## On-disk format

```
data_dir/            (0700)
  meta.json          {"term": 7, "voted_for": "node-2"}   atomic replace + fsync
  log-<epoch>.wal    records: u32 len | u32 crc32 | u64 index | u64 term | command
  snapshot.bin       u64 last_index | u64 last_term | u64 wal_epoch | u32 crc32 | KVSnapshot
```

- **Torn tail.** A record cut short by a crash during a write fails its length or CRC check at the end of the file. It is truncated on startup. This is safe because entries are only acknowledged after fsync.
- **Corruption in the middle.** A bad record in the middle of the log means real corruption, so the node refuses to start.
- **Snapshot swap.** A snapshot is installed in three steps: (1) write the next-epoch WAL holding only the entries after the snapshot, (2) atomically replace `snapshot.bin`, which names that epoch (the commit point), (3) delete the old WAL. A crash at any point leaves a consistent pair on disk. `test_crash_between_wal_rewrite_and_snapshot_swap` covers this.

## Exactly-once semantics

Each command carries `(client_id, sequence)`. The state machine stores the last sequence number and result for each client:

- A retry with an already-applied sequence returns the cached result and is not executed again.
- Clients serialize their own writes, because only the latest result is cached.
- The session table holds at most `max_sessions` entries. Eviction removes the session with the smallest `(last_index, client_id)`. That choice is deterministic, so every replica evicts the same one.
- The session table is part of every snapshot.

## Dashboard

```mermaid
flowchart LR
    B[Browser SPA<br/>React + TS] -- "HTTPS JSON + SSE<br/>session cookie, CSRF token" --> D[Dashboard BFF<br/>Starlette]
    D -- "mTLS gRPC<br/>client certificate" --> C[(KVRaft cluster)]
```

- **ClusterPoller.** Calls `Status` on every node once a second. It turns the results into a snapshot that contains no node addresses, records events (leader elected, node down or back) and derives commit throughput.
- **Live stream.** Snapshots are pushed to the browser with Server-Sent Events. The stream ends when the session expires.
- **Writes.** Key edits in the UI use `CompareAndSwap` against the value the user loaded, so two people editing the same key can't silently overwrite each other.
- **Key listing.** Uses the linearizable `Scan` RPC (sorted, prefix-filtered, paginated).

## Configuration

Each node reads a TOML file (`deploy/config/*.toml`). The config is validated at startup:

- Timing must satisfy `heartbeat < election_min <= election_max`.
- Node IDs must match certificate CNs.
- TLS is required unless `insecure = true`, and insecure mode is only allowed on loopback addresses.
