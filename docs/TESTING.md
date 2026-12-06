# Testing strategy

Distributed systems fail in rare interleavings, so example-based tests are not enough. KVRaft uses four layers of testing.

## 1. Deterministic-ish cluster simulator (`tests/sim.py`)

Whole clusters run inside one process over `SimNetwork`, which can:

- serialize every message to bytes, so nodes never share objects
- drop requests and replies (`drop_rate`), add random delay (`max_delay`), and therefore reorder messages
- split the cluster into arbitrary partitions and heal them
- **crash** a node (pending, un-fsync'ed writes are lost) and restart it from its storage

Scenario tests (`test_raft.py`) cover:

- a single stable leader
- re-election after a partition
- no leader without a majority
- pre-vote
- replication
- exactly-once retries
- a lagging follower catching up
- stale reads from a deposed leader being refused
- a full-cluster crash and restart
- snapshot install and restart from a snapshot
- repair of divergent logs after many orphaned entries

## 2. Jepsen-style linearizability checking (`tests/test_linearizability.py`)

- 5 nodes, 5% message loss, up to 10 ms delay.
- 5 concurrent clients issue random `put`, `get` and `compare-and-swap` operations on 3 keys and record each operation's start and end time and result.
- A nemesis randomly isolates the current leader, partitions the cluster and crashes/restarts nodes.
- The history is checked with a Wing & Gong search with memoization (the Porcupine algorithm), split per key (P-compositionality).
- Operations whose outcome is unknown (the client gave up) may take effect at any time after they started, or never.

The election-timeout range is deliberately wide (150–600 ms). That widens the window in which a deposed leader still believes it leads while a new leader accepts writes, which is exactly when stale reads would appear.

## 3. Mutation testing (`tests/test_mutations.py`, `make mutation`)

A test suite that passes against broken code proves nothing, so these tests break the code on purpose:

| Mutant | Caught by |
|---|---|
| Reads served without ReadIndex confirmation | `test_minority_leader_cannot_serve_stale_reads` (every run); chaos checker (some seeds) |
| Entries committed without a majority | Chaos linearizability test (3/3 seeds) |

## 4. Real gRPC + mTLS (`tests/test_grpc_security.py`)

These tests start a real 3-node cluster on localhost with certificates from `scripts/gen-certs.sh`. They check:

- CRUD operations and leader failover through the client library
- that concurrent writes from one client are all applied
- that each of the following is rejected:
  - a read-only role trying to write
  - a client using another client's session
  - a client certificate calling Raft RPCs
  - a node impersonating another node
  - a certificate from an untrusted CA
  - a connection with no client certificate
  - plaintext connections
  - oversized input
  - requests over the rate limit
  - insecure mode on a non-loopback address

## Bugs the tests found

**A stopped node kept writing to storage.** During chaos runs, a follower sometimes never caught up. The leader's replication task to it had crashed with `non-contiguous append`.

Root cause:

1. A client coroutine was still inside `read_barrier()` on a node that had just been crashed.
2. That coroutine spawned a new leadership-confirmation task on the dead node object.
3. The task contacted peers, saw a higher term, and stepped the dead node down.
4. Stepping down flushed the dead node's unsaved entries into the storage the *restarted* node was now using, corrupting it.

Fix: `stop()` now sets the role to follower, refuses to spawn new tasks, cancels tasks until none are left, and storage rejects writes after `close()`. The simulator also wraps each node's storage in a handle that fails loudly on any write after close, and fails the test if any background task crashed.

A real deployment can hit the same bug: a node object that outlives a restart inside one process, for example in an embedded use or a test harness, could corrupt durable state.

## Running

```bash
make test-py      # everything except mutations (~40 s)
make mutation     # mutation tests (~45 s)
```

Run the chaos tests in a loop to hunt for rare failures:

```bash
cd server && for i in $(seq 20); do pytest -q tests/test_linearizability.py || break; done
```
