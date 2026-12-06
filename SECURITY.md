# Security

## Reporting a vulnerability

Please report security issues privately via GitHub's **"Report a vulnerability"** button (Security tab), not in public issues.

## Threat model

**Assets:** the stored data, and the cluster's availability and consistency.

**Trust boundary:** the cluster CA. Anything holding a certificate signed by it is authenticated, and its role comes from the certificate's Common Name.

| Actor | Can | Cannot |
|---|---|---|
| Network attacker (no certificate) | Observe encrypted traffic; drop packets (availability) | Read or modify traffic; connect at all (mutual TLS is required) |
| `reader-*` certificate | `Get`, `Status` | Any write; any Raft RPC |
| `client-*` certificate | Reads and writes under its own `client_id` namespace | Raft RPCs; act as another client's session (`client_id` must start with its CN) |
| `node-*` certificate of a member | Raft RPCs, but only as itself (`leader_id` / `candidate_id` must equal its CN) | Impersonate another node |
| `node-*` certificate *not* in the membership | Nothing | Everything |

## Controls

- **Transport:** TLS 1.2+ with mutual authentication on every client and peer connection. Peer connections verify the server certificate's SAN against the expected node ID.
- **Authorization:** a method-level RBAC policy (`security.POLICY`) is enforced by a server interceptor before any handler runs. Unknown methods are rejected.
- **Input limits:**
  - key ≤ 1 KiB
  - value ≤ 1 MiB
  - `client_id` ≤ 128 bytes
  - gRPC message cap of 64 MiB
  - a bound on concurrent RPCs
  - a per-identity token-bucket rate limit
- **Storage integrity:**
  - CRC32 on every WAL record and the snapshot
  - corruption in the middle of the log stops the node instead of silently diverging
  - files are `0600` and the data directory is `0700`
- **Safe parsing:** only protobuf, JSON and fixed binary headers are read. No pickle, no eval.
- **Fail-safe configuration:** plaintext mode refuses to start unless it listens on loopback. TLS settings are mandatory otherwise.
- **Containers:**
  - non-root UID 10001, read-only root filesystem, all Linux capabilities dropped, `no-new-privileges`
  - published ports bound to `127.0.0.1`
  - keys copied into a volume readable only by the service user
- **Supply chain:**
  - hash-pinned Python dependencies (`--require-hashes`)
  - Dependabot for every ecosystem
  - CodeQL, Bandit, pip-audit, govulncheck and a Trivy image scan in CI

## Web dashboard

The dashboard is a **backend-for-frontend**: the single-page app talks only to the dashboard server, which holds the cluster client certificate.

**What reaches the browser:** minified JS/CSS (no source maps) and JSON containing node ids, roles, indices and the keys or values the signed-in user asks for. The only credential is an opaque random session id in an `HttpOnly; Secure; SameSite=Strict` `__Host-` cookie that scripts cannot read.

**What never reaches the browser:** certificates, private keys, the password hash, node network addresses, internal error details and stack traces.

**Controls:**

- **Authentication:** scrypt password hashes (N=2^15). Server-side sessions expire after 30 minutes idle or 12 hours absolute, and the session id rotates at sign-in (no session fixation).
- **Brute-force protection:** 5 failed sign-ins per client address, and 50 globally, per 15 minutes.
- **CSRF:** a per-session token in the `X-CSRF-Token` header plus an `Origin` check on every state-changing request.
- **Content-Security-Policy:** `default-src 'none'`. Only this origin's scripts, styles, fonts and API, with no inline scripts and no third-party hosts (fonts are bundled), plus `frame-ancestors 'none'`.
- **Other headers:** HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy: no-referrer`, COOP/CORP and `Permissions-Policy`. The `Server` header is removed.
- **Input handling:** a 2 MiB body cap, JSON-only APIs, length checks on every field and path-traversal-safe static serving.
- **Least privilege:** a read-only mode (and a `reader-*` certificate to enforce it at the cluster too).
- **Safe defaults:** refuses plain HTTP on non-loopback addresses unless explicitly opted in for a localhost-published container port.
- **CI scan:** `npm run check:bundle` fails the build if the bundle contains anything that looks secret.

Remember that any code sent to a browser can be read by its user. The design goal is that nothing *sensitive* is ever sent.

## Known limitations

- **No certificate revocation (CRL/OCSP) yet.** Use short-lived certificates, or rotate the CA if a key leaks.
- **The metrics endpoint is plain HTTP without authentication.** It only exposes counters (no keys or values). Keep it on an internal network; Docker Compose does not publish it.
- **Data at rest is not encrypted by KVRaft.** Use disk or volume encryption.
- **A compromised member node can break consistency.** Raft tolerates crash failures, not Byzantine ones.
- **`gen-certs.sh` is for development.** Production should use a real PKI (Vault, cert-manager, a cloud CA) and keep the CA key offline.
