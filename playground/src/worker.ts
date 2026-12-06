/// <reference lib="webworker" />
// Runs Pyodide (CPython compiled to WebAssembly) and the KVRaft playground off
// the main thread, so animations stay smooth. Everything is loaded from this
// site: no CDN, no third-party requests.

type PyProxy = {
  (...args: unknown[]): unknown;
  [k: string]: (...args: unknown[]) => Promise<unknown>;
};

interface Py {
  runPython(code: string): unknown;
  runPythonAsync(code: string): Promise<unknown>;
  unpackArchive(buf: ArrayBuffer, format: string, opts?: { extractDir?: string }): void;
}

const scope = self as unknown as DedicatedWorkerGlobalScope;
let py: Py | null = null;
let pg: PyProxy | null = null;
let generation = 0;
const post = (m: unknown) => scope.postMessage(m);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function load() {
  post({ type: "progress", text: "Downloading Python (WebAssembly)…" });
  const url = new URL("/pyodide/pyodide.mjs", scope.location.origin).href;
  const mod = (await import(/* @vite-ignore */ url)) as { loadPyodide: (o: object) => Promise<Py> };
  py = await mod.loadPyodide({ indexURL: "/pyodide/", stdout: () => {}, stderr: () => {} });
  post({ type: "progress", text: "Loading KVRaft…" });
  const [wheel, src] = await Promise.all(
    ["/py/protobuf-7.36.2-py3-none-any.whl", "/py/kvraft.zip"].map((u) => fetch(u).then((r) => r.arrayBuffer())),
  );
  py.unpackArchive(wheel!, "wheel");
  py.unpackArchive(src!, "zip", { extractDir: "/home/pyodide/lib" });
  await py.runPythonAsync(
    "import sys, logging\nsys.path.insert(0, '/home/pyodide/lib')\nlogging.disable(logging.CRITICAL)",
  );
}

async function start(size: number) {
  if (!py) await load();
  if (pg) {
    await pg.stop!();
    pg = null;
  }
  const gen = ++generation;
  pg = py!.runPython(`from kvraft.playground import Playground\nPlayground(${size})`) as PyProxy;
  await pg.start!();
  post({ type: "ready", size });
  while (gen === generation && pg) {
    try {
      post({ type: "state", state: await pg.state!() });
    } catch (e) {
      post({ type: "error", message: String(e) });
    }
    await sleep(160);
  }
}

const allowed = new Set(["crash", "restart", "isolate", "split", "heal", "set_loss", "put", "get"]);

scope.onmessage = async (e: MessageEvent) => {
  const { id, name, args } = e.data as { id: number; name: string; args: unknown[] };
  try {
    if (name === "start") {
      void start(Number(args[0]) || 5).catch((err) => post({ type: "fatal", message: String(err) }));
      post({ type: "result", id, result: null });
      return;
    }
    if (!pg || !allowed.has(name)) throw new Error(`unknown command ${name}`);
    const result = await pg[name]!(...args);
    post({ type: "result", id, result: result ?? null });
  } catch (err) {
    post({ type: "result", id, error: String(err) });
  }
};
