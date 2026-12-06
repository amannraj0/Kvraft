import { useState, type FormEvent } from "react";
import type { ClusterState, OpResult } from "../types";

type Op = (name: string, ...args: unknown[]) => Promise<OpResult | null>;

export function NodesPanel({
  state,
  selected,
  onSelect,
  op,
}: {
  state: ClusterState;
  selected: string | null;
  onSelect: (id: string) => void;
  op: Op;
}) {
  return (
    <section className="card nodes-card" aria-labelledby="node-title">
      <h2 id="node-title">Servers</h2>
      <ul className="node-list">
        {state.nodes.map((n) => {
          const cut = !!n.isolated && state.partitioned;
          const status = !n.up ? "crashed" : cut ? "cut off" : n.role;
          return (
            <li key={n.id} className={selected === n.id ? "is-selected" : ""}>
              <button className="node-row" onClick={() => onSelect(n.id)} aria-pressed={selected === n.id}>
                <span className={`node-dot dot-${!n.up ? "crashed" : n.role}`} aria-hidden="true" />
                <span className="node-name">{n.id}</span>
                <span className={`pill pill-${!n.up ? "crashed" : cut ? "crashed" : n.role}`}>{status}</span>
                <span className="node-meta">
                  term {n.term}, log #{n.lastIndex}
                </span>
              </button>
              {selected === n.id && (
                <div className="node-actions">
                  {n.up ? (
                    <button className="btn danger" onClick={() => op("crash", n.id)}>
                      Crash
                    </button>
                  ) : (
                    <button className="btn primary" onClick={() => op("restart", n.id)}>
                      Restart
                    </button>
                  )}
                  {n.up && !cut && (
                    <button className="btn" onClick={() => op("isolate", n.id)}>
                      Cut off network
                    </button>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <p className="muted small">Select a server here or in the cluster view to crash, restart or isolate it.</p>
    </section>
  );
}

export function ClientPanel({ op }: { op: Op }) {
  const [key, setKey] = useState("color");
  const [value, setValue] = useState("blue");
  const [busy, setBusy] = useState<"" | "write" | "read">("");
  const [result, setResult] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const write = async (e: FormEvent) => {
    e.preventDefault();
    setBusy("write");
    setResult(null);
    const r = await op("put", key, value);
    setBusy("");
    if (r?.ok) setResult({ tone: "ok", text: `Committed by ${r.leader} in ${r.ms} ms` });
    else setResult({ tone: "error", text: r?.error ?? "Write failed" });
  };
  const read = async () => {
    setBusy("read");
    setResult(null);
    const r = await op("get", key);
    setBusy("");
    if (r?.ok) setResult({ tone: "ok", text: r.found ? `${key} = ${r.value} (read from ${r.leader})` : `${key} is not set` });
    else setResult({ tone: "error", text: r?.error ?? "Read failed" });
  };

  return (
    <section className="card" aria-labelledby="client-title">
      <h2 id="client-title">Client</h2>
      <form className="kv" onSubmit={write}>
        <label>
          Key
          <input value={key} maxLength={40} onChange={(e) => setKey(e.target.value)} spellCheck={false} required />
        </label>
        <label>
          Value
          <input value={value} maxLength={40} onChange={(e) => setValue(e.target.value)} spellCheck={false} />
        </label>
        <div className="row">
          <button className="btn primary" type="submit" disabled={!!busy || !key}>
            {busy === "write" ? "Writing…" : "Write"}
          </button>
          <button className="btn" type="button" onClick={read} disabled={!!busy || !key}>
            {busy === "read" ? "Reading…" : "Read"}
          </button>
        </div>
      </form>
      {result && (
        <p className={result.tone === "ok" ? "ok" : "err"} role={result.tone === "ok" ? "status" : "alert"}>
          {result.text}
        </p>
      )}
    </section>
  );
}

export function NetworkPanel({ state, op, reset }: { state: ClusterState; op: Op; reset: (n: number) => void }) {
  const [size, setSize] = useState(state.nodes.length);
  return (
    <section className="card" aria-labelledby="net-title">
      <h2 id="net-title">Network</h2>
      <div className="row">
        {state.partitioned ? (
          <button className="btn primary" onClick={() => op("heal")}>
            Heal the network
          </button>
        ) : (
          <button className="btn" onClick={() => op("split")}>
            Split the network
          </button>
        )}
      </div>
      <label className="range">
        <span>
          Message loss <output>{Math.round(state.loss * 100)}%</output>
        </span>
        <input
          type="range"
          min={0}
          max={40}
          step={5}
          value={Math.round(state.loss * 100)}
          onChange={(e) => op("set_loss", Number(e.target.value) / 100)}
        />
      </label>
      <div className="reset">
        <label>
          Cluster size
          <select value={size} onChange={(e) => setSize(Number(e.target.value))}>
            <option value={3}>3 nodes</option>
            <option value={5}>5 nodes</option>
            <option value={7}>7 nodes</option>
          </select>
        </label>
        <button className="btn ghost" onClick={() => reset(size)}>
          Start over
        </button>
      </div>
    </section>
  );
}
