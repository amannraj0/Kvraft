# KVRaft Playground

The real KVRaft consensus code (`server/src/kvraft/raft.py` and friends), compiled to WebAssembly with
[Pyodide](https://pyodide.org) and running in a Web Worker, plus a React UI to break the cluster and watch it
recover.

```bash
npm ci
npm run dev       # http://localhost:5173
npm run build     # dist/, ready for Netlify (see netlify.toml)
```

- `scripts/prepare-python.mjs` stages the Pyodide runtime and a zip of the KVRaft modules. It also checks the
  vendored protobuf wheel against a pinned SHA-256 hash.
- Everything is self-hosted: no CDN, no trackers. The CSP allows only this site plus `wasm-unsafe-eval`, which
  WebAssembly needs.
- The Python side is `kvraft.playground.Playground`; the worker calls its async methods and polls `state()` about 6
  times a second.

Deployment: [../docs/DEPLOY.md](../docs/DEPLOY.md).
