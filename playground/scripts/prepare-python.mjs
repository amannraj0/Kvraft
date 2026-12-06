// Stages everything the browser needs to run KVRaft's Python code:
//   public/pyodide/   the Pyodide runtime (self-hosted: no CDN, works with a strict CSP)
//   public/py/        KVRaft's Python sources (zip) + the pure-Python protobuf wheel
// The wheel is vendored and checked against a pinned SHA-256 (supply-chain integrity).
import { createHash } from "node:crypto";
import { cpSync, mkdirSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { zipSync } from "fflate";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const pub = join(root, "public");
const PROTOBUF = "protobuf-7.36.2-py3-none-any.whl";
const PROTOBUF_SHA256 = "bdb3a345d48db958e6ce1f18e508beb0cc981d64f24088427549c866cd039f1e";

rmSync(join(pub, "pyodide"), { recursive: true, force: true });
rmSync(join(pub, "py"), { recursive: true, force: true });
mkdirSync(join(pub, "pyodide"), { recursive: true });
mkdirSync(join(pub, "py"), { recursive: true });

const pyo = join(root, "node_modules", "pyodide");
for (const f of ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]) {
  cpSync(join(pyo, f), join(pub, "pyodide", f));
}

const wheel = readFileSync(join(root, "vendor", PROTOBUF));
const sha = createHash("sha256").update(wheel).digest("hex");
if (sha !== PROTOBUF_SHA256) throw new Error(`protobuf wheel checksum mismatch: ${sha}`);
writeFileSync(join(pub, "py", PROTOBUF), wheel);

// Only the modules the playground imports: no gRPC server, TLS, or dashboard code ships.
const src = join(root, "..", "server", "src", "kvraft");
const files = ["__init__.py", "raft.py", "storage.py", "state_machine.py", "service.py", "simulation.py",
  "playground.py", "v1/__init__.py", "v1/kvraft_pb2.py"];
const entries = {};
for (const f of files) entries[`kvraft/${f}`] = new Uint8Array(readFileSync(join(src, f)));
writeFileSync(join(pub, "py", "kvraft.zip"), zipSync(entries, { level: 9 }));
console.log(`staged Pyodide + ${files.length} KVRaft modules`);
