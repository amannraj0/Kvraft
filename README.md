<p align="center">
  <img src="playground/public/favicon.svg" width="72" alt="KVRaft logo">
</p>

<h1 align="center">KVRaft</h1>

<p align="center">
  <b>A fault-tolerant, linearizable key-value store built from scratch on the Raft consensus algorithm.</b><br>
  Python server · Go and Java clients · mutual TLS · chaos-tested · live web dashboard · runs in your browser
</p>

<p align="center">
  <a href="https://kvraft.netlify.app"><img alt="Live demo" src="https://img.shields.io/badge/live%20demo-kvraft.netlify.app-5b6cff?style=for-the-badge"></a>
</p>

<p align="center">
  <a href="https://github.com/amannraj0/kvraft/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/amannraj0/kvraft/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/amannraj0/kvraft/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/amannraj0/kvraft/actions/workflows/codeql.yml/badge.svg"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3776ab">
  <img alt="Go" src="https://img.shields.io/badge/go-1.23%2B-00add8">
  <img alt="Java 17+" src="https://img.shields.io/badge/java-17%2B-e76f00">
  <img alt="Tests" src="https://img.shields.io/badge/tests-65%20passing-2ea44f">
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/license-MIT-blue"></a>
</p>

<p align="center">
  <a href="https://kvraft.netlify.app"><img src="docs/images/playground-failover.gif" width="100%" alt="Live playground: a value is written, the leader is crashed, the remaining servers elect a new leader within a second and the next write still commits"></a>
  <br><sub>The live playground running the real Python Raft code in the browser: write a key, crash the leader, watch a new leader get elected, keep writing.</sub>
</p>

## In 30 seconds

KVRaft stores keys and values on 3 or 5 servers. Any minority of them can crash, restart or be cut off from the network and the store keeps answering correctly: **no committed write is ever lost and no read ever returns stale data** (linearizability). An automated Jepsen-style test suite proves this on every commit by injecting failures and checking the recorded history.

| | |
|---|---|
| **Try it** | Open **[kvraft.netlify.app](https://kvraft.netlify.app)**, no install needed. Crash servers, split the network and watch elections live. |
| **What I built** | Raft consensus with pre-vote, check-quorum, ReadIndex reads, group commit, snapshots and exactly-once client sessions; a crash-safe write-ahead log; mutual-TLS gRPC with role-based access; a secure web dashboard; Go and Java clients. |
| **How it's verified** | 65 automated tests, including a linearizability checker run against randomized crashes, partitions and packet loss, plus mutation tests that confirm the suite catches deliberately injected consensus bugs. |
| **Stack** | Python (asyncio, gRPC, Starlette), Go, Java, Protocol Buffers, React + TypeScript, WebAssembly (Pyodide), Docker, GitHub Actions. |

### A 2-minute code tour

| If you want to see… | Look at |
|---|---|
| The consensus algorithm | [`server/src/kvraft/raft.py`](server/src/kvraft/raft.py) |
| Crash-safe storage (CRC-checked WAL, atomic snapshots) | [`server/src/kvraft/storage.py`](server/src/kvraft/storage.py) |
| mTLS identity, role-based access, rate limiting | [`server/src/kvraft/security.py`](server/src/kvraft/security.py) |
| The linearizability checker | [`server/tests/linearizability.py`](server/tests/linearizability.py) |
| Chaos tests (crashes, partitions, packet loss) | [`server/tests/test_linearizability.py`](server/tests/test_linearizability.py) |
| The API contract shared by all languages | [`proto/kvraft/v1/kvraft.proto`](proto/kvraft/v1/kvraft.proto) |
| Go and Java clients | [`clients/go`](clients/go) · [`clients/java`](clients/java) |
| Design write-up | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/TESTING.md`](docs/TESTING.md) |

## Screenshots

**Browser playground** ([live](https://kvraft.netlify.app)): the same Raft code compiled to WebAssembly, with a cluster map, per-server replicated logs, guided challenges and a plain-English event history.

![Raft playground with a healthy 5-server cluster, the replicated logs of every server, and guided challenges](docs/images/playground.png)

**Operations dashboard** for a real 3-server cluster: a server has just been cut off, and the other two keep serving reads and writes because they are still a majority.

![Dashboard showing node-3 unreachable while node-1 and node-2 keep serving as a majority](docs/images/dashboard-chaos.png)

**Leader failover under load:** seconds after the leader is killed during a load test, a new leader serves term 2 and throughput recovers.

![Dashboard seconds after the leader was killed during a load test: a new leader serves term 2, the old leader shows as unreachable, and throughput recovers](docs/images/dashboard-failover.png)

---

## Highlights

| Area | What's implemented |
|---|---|
| **Consensus** | Raft from the paper, written from scratch: leader election, log replication, fast conflict backtracking, and safe commit rules (§5.4.2) |
| **Production extensions** | **Pre-vote** and **check-quorum** (Raft thesis §9.6), so a node rejoining after a partition can't disrupt the cluster. **ReadIndex** linearizable reads that skip the log, with shared confirmation rounds. **Group commit** that batches many proposals into one fsync |
| **Durability** | CRC-checked write-ahead log with torn-write recovery. Log compaction via snapshots and **InstallSnapshot**. A crash-atomic snapshot/WAL swap based on epochs |
| **Exactly-once writes** | Client sessions (`client_id`, `sequence`) deduplicate retries. Eviction of old sessions is deterministic |
| **Security** | Mutual TLS everywhere. Role-based access (node / client / read-only reader) taken from the certificate CN. Anti-impersonation checks on Raft RPCs. `client_id` is bound to the certificate. Per-identity rate limiting, input size limits, and hardened non-root containers. Bandit, CodeQL, pip-audit, govulncheck and Trivy run in CI |
| **Testing** | In-process cluster simulator that drops, delays, reorders and partitions messages and crashes nodes. A **linearizability checker** (Wing & Gong / Porcupine algorithm). **Mutation testing** shows the suite catches injected consensus bugs |
| **Polyglot** | Python 3.12+ server (asyncio + gRPC). Go CLI and load generator. Java client library and CLI. One `.proto` contract |
| **Web dashboard** | Animated cluster map, health KPIs, live write-throughput and linearizable read-latency charts, a built-in load generator, a per-node replicated-log view, election and failure events, and a key editor whose saves use compare-and-swap so concurrent edits are never lost. Built as a backend-for-frontend: the browser never sees certificates, node addresses or credentials |
| **Playground** | The same Raft core compiled to WebAssembly with Pyodide, hosted as a static site. Visitors crash nodes, partition the network and watch elections, replication and log repair, with guided challenges and live message animation |
| **Public demo mode** | Password-less guest access with tight limits (`guest:` key namespace, quotas, global cooldowns, automatic reset), an mTLS-authorized `Admin.Isolate` chaos RPC, and Caddy HTTPS, all set up by one script |
| **Operations** | Prometheus metrics (term, commit index, follower lag, RPC latency histograms), structured JSON logs, Docker Compose, a TOML config that is validated at startup |

## Architecture

```mermaid
flowchart LR
    subgraph Clients
      PY[Python client / kvraft-cli]
      GO[Go kvctl / kvbench]
      JV[Java KvClient]
    end
    subgraph Cluster["KVRaft cluster (mTLS gRPC)"]
      L[(node-1<br/>LEADER)]
      F1[(node-2<br/>follower)]
      F2[(node-3<br/>follower)]
    end
    PY & GO & JV -- "KV API (Put/Get/CAS/Delete)" --> L
    L -- "AppendEntries / InstallSnapshot" --> F1 & F2
    F1 & F2 -. "redirect: x-kvraft-leader" .-> PY
```

Inside one node:

```mermaid
flowchart TB
    G[gRPC server<br/>mTLS + AuthInterceptor<br/>RBAC, rate limiting] --> S[KVService<br/>validation, sessions]
    G --> RS[Raft servicer<br/>sender == cert CN]
    S --> R[RaftNode<br/>election, replication,<br/>ReadIndex, group commit]
    RS --> R
    R --> W[(FileStorage<br/>CRC WAL + snapshots)]
    R --> SM[KV state machine<br/>dedup table]
    R --> T[GrpcTransport] --> P((peers))
```

The Raft core never imports gRPC. It talks to peers through a three-method `Transport` interface, which lets the test suite run whole clusters in one process over a simulated network. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for request flows, the on-disk format and the concurrency model.

## Results

Measured on a **2-vCPU cloud VM**: 3 nodes, mutual TLS, fsync on, Python client with 32 closed-loop workers, 128-byte values. These are single-machine numbers, so all nodes and the client share 2 cores. Run `make bench` on your own hardware and replace them.

| Workload | Throughput | p50 | p99 |
|---|---|---|---|
| 90% reads / 10% writes | ~1,700 ops/s | read 18.5 ms · write 6.6 ms | read 42 ms · write 15 ms |
| 100% writes | ~1,040 ops/s | 29 ms | 55 ms |
| Leader killed (`SIGKILL`) | writes resume in **0.6–2.0 s** (median 0.85 s over 5 trials) | | |

Correctness results are in [docs/TESTING.md](docs/TESTING.md). Chaos histories (5 nodes, 5% packet loss, random partitions and crashes) are checked for linearizability. Mutation testing confirms that the suite fails when ReadIndex or the quorum commit rule is broken.

## Quick start

**Requirements:** Python 3.12+, OpenSSL. Optional: Docker, Go 1.23+, Java 17+ with Maven.

```bash
git clone https://github.com/amannraj0/kvraft && cd kvraft
make install          # pip install -e "server[dev,client]"
make certs            # private CA + node-1..3, client-admin, reader-dashboard certificates
make run-local        # 3-node TLS cluster on 127.0.0.1:7001-7003
```

In another terminal:

```bash
CERTS="--ca deploy/certs/ca.pem --cert deploy/certs/client-admin.pem --key deploy/certs/client-admin.key"
kvraft-cli $CERTS put greeting hello
kvraft-cli $CERTS get greeting                 # hello
kvraft-cli $CERTS cas greeting hello hi        # swapped
kvraft-cli $CERTS status                       # role, term, commit index of every node
```

### Docker (hardened containers)

```bash
make up                                                     # 3 nodes, read-only rootfs, no capabilities, non-root
docker compose -f deploy/docker-compose.yml stop node-1     # kill a node and keep using the cluster
docker compose -f deploy/docker-compose.yml --profile monitoring up -d   # + Prometheus on :9090
```

### Web dashboard

```bash
make dashboard        # builds the UI, asks for a password once, serves http://127.0.0.1:8080
# or in Docker:
make dashboard-password && docker compose -f deploy/docker-compose.yml --profile dashboard up --build -d
```

Click **Start load test**, then stop a node while it runs: the map, charts and log show the election, the dip and the recovery live.

![Dashboard during a load test](docs/images/dashboard-load-test.png)

### Go and Java clients

```bash
make proto-go                     # generate Go gRPC code (needs protoc + protoc-gen-go[-grpc])
cd clients/go && go run ./cmd/kvctl -ca ../../deploy/certs/ca.pem \
    -cert ../../deploy/certs/client-admin.pem -key ../../deploy/certs/client-admin.key get greeting
make bench                        # Go load generator: throughput + p50/p95/p99

cd clients/java && mvn -q package # generates code from the same .proto
java -jar target/kvraft-client-1.0.0-all.jar --ca ../../deploy/certs/ca.pem \
    --cert ../../deploy/certs/client-admin.pem --key ../../deploy/certs/client-admin.key status
```

```java
try (KvClient kv = KvClient.builder()
        .addresses(List.of("127.0.0.1:7001", "127.0.0.1:7002", "127.0.0.1:7003"))
        .tls(Path.of("ca.pem"), Path.of("client-admin.pem"), Path.of("client-admin.key"))
        .build()) {
    kv.put("greeting", "hello".getBytes(UTF_8));
    boolean acquired = kv.compareAndSwap("lock", null, "me".getBytes(UTF_8)); // distributed lock
}
```

## How it works (short version)

1. **Election.** Followers that stop hearing from a leader first run a *pre-vote*: "would you vote for me?". Only if a majority says yes do they increase their term and campaign. A node that was cut off can't force a pointless election when it returns.
2. **Writes.** The leader appends the command to its log, fsyncs a whole batch at once, and replicates it. Once a majority has stored it, the entry is committed and applied, and the client gets the result. Followers that fall too far behind receive a snapshot instead of old log entries.
3. **Reads.** The leader records its commit index, then confirms it is still leader by hearing from a majority. Only after that does it answer from memory. A deposed leader that doesn't know it was replaced can never return stale data.
4. **Retries.** Every write carries `(client_id, sequence)`. If a client times out and retries, the state machine recognizes the duplicate and returns the cached result instead of applying it twice.

## Security model

| Threat | Control |
|---|---|
| Eavesdropping / tampering on the network | TLS on every connection; plaintext is rejected |
| Unknown clients | Mutual TLS: a certificate signed by the cluster CA is required |
| A client forging Raft traffic (e.g. a fake leader) | Raft RPCs accept only `node-*` certificates that are cluster members, and `leader_id`/`candidate_id` must equal the caller's certificate CN |
| One client hijacking another's session to drop its writes | `client_id` must be `<CN>` or start with `<CN>/` |
| Read-only consumers writing | `reader-*` role: `Get`/`Status` only |
| Abuse / DoS | Per-identity token-bucket rate limit, max concurrent RPCs, message size cap, key/value size limits |
| Disk tampering / corruption | CRC32 on every WAL record and the snapshot; files `0600`, directory `0700`; no pickle or eval anywhere |
| Container breakout blast radius | Non-root UID 10001, read-only rootfs, all capabilities dropped, `no-new-privileges`, ports bound to localhost |
| Vulnerable dependencies | Hash-pinned `requirements.lock`, pip-audit, govulncheck, Trivy image scan, Dependabot, CodeQL |

**Dashboard (web) security.** The browser talks only to the dashboard's own backend, which holds the mTLS client certificate server-side. The browser receives:

- no certificates, keys or node addresses
- no stack traces or source maps (minified build only)
- only an opaque, `HttpOnly`, `Secure`, `SameSite=Strict` session cookie

Other controls:

- scrypt password hashing, server-side sessions with idle and absolute timeouts, and session rotation at sign-in
- login throttling against brute force and credential stuffing
- a CSRF token plus an Origin check on every write
- a strict Content-Security-Policy (no inline scripts, no third-party hosts; fonts are self-hosted)
- HSTS, `nosniff`, framing disabled and a no-referrer policy
- request size limits and a read-only mode
- CI fails if the shipped bundle contains a private key, password hash, token, private IP or source map

Accidental exposure is blocked as well: insecure (plaintext) mode refuses to start unless it listens on loopback. See [SECURITY.md](SECURITY.md) for the full threat model and known limitations.

## Project layout

```
proto/kvraft/v1/kvraft.proto   one API contract for all languages
server/src/kvraft/
  raft.py            consensus core (election, replication, ReadIndex, snapshots)
  storage.py         CRC write-ahead log + crash-atomic snapshots
  state_machine.py   deterministic KV store + exactly-once sessions
  service.py         validation + KV operations (transport-independent)
  grpc_server.py     gRPC servicers and peer transport
  security.py        mTLS identity, RBAC, rate limiting
  config.py · metrics.py · client.py · __main__.py
  dashboard/         secure backend-for-frontend (auth, sessions, CSRF, CSP, live stream)
server/tests/        simulator, nemesis, linearizability checker, mTLS + dashboard security tests
dashboard/           React + TypeScript UI (cluster map, charts, load test, log ladder, key editor)
playground/          browser playground: Pyodide worker running the real Raft code + React UI (Netlify)
deploy/cloud/        public deployment: Caddy HTTPS overlay and one-command VM setup
clients/go/          Go client library, kvctl CLI, kvbench load generator
clients/java/        Java client library + CLI (Maven, code generated from proto)
deploy/              Docker Compose, node configs, Prometheus
scripts/             certificate generation, local cluster, Python benchmark
docs/                architecture, testing strategy, deployment guide
```

## Testing

```bash
make test-py     # 65 tests: Raft scenarios, chaos + linearizability, storage, mTLS, dashboard security
make lint        # ruff, ruff format, mypy --strict, bandit, go vet
make test        # Python + Go + Java
```

## Design decisions and trade-offs

- **asyncio, single-threaded core.** Raft handlers never `await`, so each one runs atomically and the core needs no locks at all. The cost is throughput limited to one core per node. That is the right trade for correctness and readability in a Python implementation.
- **ReadIndex instead of leader leases.** Leases are faster but depend on bounded clock drift. ReadIndex costs one heartbeat round per batch of reads but is safe under any clock behavior.
- **Pre-vote + check-quorum.** Together they stop a flapping or partitioned node from causing needless elections, which etcd learned the hard way in production.
- **Snapshots are whole-state and synchronous.** Simple and correct. Fine for state that fits in memory; chunked, streaming snapshots are on the roadmap.

## Roadmap

- [ ] Dynamic membership changes (joint consensus or single-server changes)
- [ ] Leadership transfer (TimeoutNow) for zero-downtime upgrades
- [ ] Chunked, streaming InstallSnapshot for large states
- [ ] Multi-Raft sharding by key range
- [ ] Certificate revocation (CRL/OCSP) and automatic rotation

## References

- D. Ongaro, J. Ousterhout. *In Search of an Understandable Consensus Algorithm* (USENIX ATC 2014)
- D. Ongaro. *Consensus: Bridging Theory and Practice* (PhD thesis, 2014): pre-vote, ReadIndex
- M. Herlihy, J. Wing. *Linearizability: A Correctness Condition for Concurrent Objects* (1990)
- A. Athalye. *Porcupine*, a fast linearizability checker

## License

[MIT](LICENSE)
