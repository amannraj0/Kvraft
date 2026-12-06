import { useEffect, useRef, useState } from "react";
import type { ClusterState } from "../types";

const STEPS = [
  { id: "write", title: "Write a key", hint: "Use the Client panel. The leader replicates it before it counts as committed." },
  { id: "failover", title: "Crash the leader", hint: "Click the leader, crash it, and watch the others hold an election." },
  { id: "split", title: "Write during a network split", hint: "Split the network, then write. Only the majority side can commit." },
  { id: "converge", title: "Heal it and let the logs match", hint: "Heal the network and restart crashed nodes. Every log ends up identical." },
] as const;

type Done = Record<(typeof STEPS)[number]["id"], boolean>;

export function Challenges({ state }: { state: ClusterState }) {
  const [done, setDone] = useState<Done>({ write: false, failover: false, split: false, converge: false });
  const seen = useRef(new Set<string>());
  const crashedLeaderAt = useRef<number | null>(null);
  const splitActive = useRef(false);

  useEffect(() => {
    const fresh = [...state.events].reverse().filter((e) => !seen.current.has(`${e.t}${e.text}`));
    const next = { ...done };
    for (const e of fresh) {
      seen.current.add(`${e.t}${e.text}`);
      if (e.kind === "write") {
        next.write = true;
        if (splitActive.current) next.split = true;
      }
      if (e.kind === "crash" && e.text.includes("was the leader")) crashedLeaderAt.current = e.t;
      if (e.kind === "leader" && crashedLeaderAt.current && e.t >= crashedLeaderAt.current) next.failover = true;
      if (e.kind === "partition" && e.text.startsWith("Network split")) splitActive.current = true;
      if (e.kind === "heal") splitActive.current = false;
    }
    const up = state.nodes.every((n) => n.up);
    const leader = state.nodes.find((n) => n.id === state.leader);
    if (next.split && up && !state.partitioned && leader) {
      const same = state.nodes.every((n) => n.lastIndex === leader.lastIndex && n.commit === leader.commit);
      if (same) next.converge = true;
    }
    if (JSON.stringify(next) !== JSON.stringify(done)) setDone(next);
  }, [state, done]);

  const count = Object.values(done).filter(Boolean).length;
  return (
    <section className="card challenges" aria-labelledby="ch-title">
      <div className="ch-head">
        <h2 id="ch-title">Try this</h2>
        <span className="muted small">
          {count} of {STEPS.length} done
        </span>
      </div>
      <ol>
        {STEPS.map((s) => (
          <li key={s.id} className={done[s.id] ? "done" : ""}>
            <span className="check" aria-hidden="true" />
            <div>
              <strong>{s.title}</strong>
              <span className="muted small">{s.hint}</span>
            </div>
            <span className="visually-hidden">{done[s.id] ? "(done)" : "(not done yet)"}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
