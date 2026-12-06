import { useCallback, useEffect, useRef, useState } from "react";
import type { ClusterState, OpResult } from "./types";

export type Phase = "loading" | "ready" | "failed";

export function usePlayground() {
  const worker = useRef<Worker | null>(null);
  const pending = useRef(new Map<number, (v: { result?: unknown; error?: string }) => void>());
  const nextId = useRef(1);
  const [phase, setPhase] = useState<Phase>("loading");
  const [progress, setProgress] = useState("Starting…");
  const [state, setState] = useState<ClusterState | null>(null);
  const [fatal, setFatal] = useState("");

  const call = useCallback((name: string, ...args: unknown[]) => {
    return new Promise<{ result?: unknown; error?: string }>((resolve) => {
      const id = nextId.current++;
      pending.current.set(id, resolve);
      worker.current?.postMessage({ id, name, args });
    });
  }, []);

  useEffect(() => {
    const w = new Worker(new URL("./worker.ts", import.meta.url), { type: "module" });
    worker.current = w;
    w.onmessage = (e: MessageEvent) => {
      const m = e.data;
      if (m.type === "progress") setProgress(m.text);
      else if (m.type === "ready") setPhase("ready");
      else if (m.type === "state") setState(JSON.parse(m.state) as ClusterState);
      else if (m.type === "fatal") {
        setFatal(m.message);
        setPhase("failed");
      } else if (m.type === "result") {
        pending.current.get(m.id)?.(m);
        pending.current.delete(m.id);
      }
    };
    w.onerror = () => {
      setFatal("Your browser couldn't start the WebAssembly runtime.");
      setPhase("failed");
    };
    void call("start", 5);
    return () => w.terminate();
  }, [call]);

  const op = useCallback(
    async (name: string, ...args: unknown[]): Promise<OpResult | null> => {
      const r = await call(name, ...args);
      if (r.error) return { ok: false, error: r.error };
      return typeof r.result === "string" ? (JSON.parse(r.result) as OpResult) : null;
    },
    [call],
  );

  const reset = useCallback(
    async (size: number) => {
      setState(null);
      await call("start", size);
    },
    [call],
  );

  return { phase, progress, state, fatal, op, reset };
}
