import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { ClusterState, Message, NodeState } from "../types";
import { termColor } from "../colors";

// Nodes sit on an ellipse so the drawing fills a wide card.
const W = 760;
const H = 490;
const CX = W / 2;
const CY = 245;
const RX = 270;
const RY = 165;
const NR = 36;

interface Packet extends Message {
  born: number;
}

function layout(n: number) {
  return Array.from({ length: n }, (_, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
    return { x: CX + RX * Math.cos(a), y: CY + RY * Math.sin(a) };
  });
}

export function ClusterCanvas({
  state,
  selected,
  onSelect,
}: {
  state: ClusterState;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const pos = new Map(state.nodes.map((n, i) => [n.id, layout(state.nodes.length)[i]!]));
  const [packets, setPackets] = useState<Packet[]>([]);
  const seen = useRef(0);

  useEffect(() => {
    const now = performance.now();
    const fresh = state.messages.filter((m) => m.id > seen.current);
    if (fresh.length) seen.current = Math.max(...fresh.map((m) => m.id));
    setPackets((prev) => [
      ...prev.filter((p) => now - p.born < Math.max(p.delay * 1000, 400) + 200),
      ...fresh.slice(-60).map((m) => ({ ...m, born: now })),
    ]);
  }, [state]);

  const connected = (a: string, b: string) =>
    !state.partitioned || (state.groups[a] ?? -1) === (state.groups[b] ?? -1);

  const links: [NodeState, NodeState][] = [];
  state.nodes.forEach((a, i) =>
    state.nodes.slice(i + 1).forEach((b) => {
      if (a.up && b.up && connected(a.id, b.id)) links.push([a, b]);
    }),
  );

  return (
    <svg className="canvas" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={describe(state)}>
      {links.map(([a, b]) => {
        const p = pos.get(a.id)!;
        const q = pos.get(b.id)!;
        return <line key={`${a.id}-${b.id}`} className="mesh" x1={p.x} y1={p.y} x2={q.x} y2={q.y} />;
      })}
      {packets.map((m) => {
        const p = pos.get(m.src);
        const q = pos.get(m.dst);
        if (!p || !q) return null;
        const style = {
          "--x1": `${p.x}px`,
          "--y1": `${p.y}px`,
          "--x2": `${q.x}px`,
          "--y2": `${q.y}px`,
          "--xm": `${(p.x + q.x) / 2}px`,
          "--ym": `${(p.y + q.y) / 2}px`,
          animationDuration: `${Math.max(m.delay * 1000, 260)}ms`,
        } as CSSProperties;
        return (
          <circle
            key={m.id}
            className={`packet packet-${m.kind} ${m.outcome === "lost" ? "packet-lost" : ""}`}
            r={m.kind === "heartbeat" ? 4.5 : 7}
            style={style}
          />
        );
      })}
      {state.nodes.map((n) => (
        <Node key={n.id} n={n} x={pos.get(n.id)!.x} y={pos.get(n.id)!.y} selected={selected === n.id} onSelect={onSelect} />
      ))}
    </svg>
  );
}

function Node({ n, x, y, selected, onSelect }: { n: NodeState; x: number; y: number; selected: boolean; onSelect: (id: string) => void }) {
  const C = 2 * Math.PI * (NR + 8);
  const timer = n.up && n.role !== "leader" && n.timer != null ? Math.min(1, n.timer) : 0;
  const labelBelow = y >= CY - 10;
  const ly = labelBelow ? y + NR + 28 : y - NR - 32;
  const status = !n.up ? "Crashed" : n.isolated ? "Cut off" : n.role[0]!.toUpperCase() + n.role.slice(1);
  return (
    <g
      className={`node role-${n.up ? n.role : "crashed"} ${n.isolated ? "is-isolated" : ""} ${selected ? "is-selected" : ""}`}
      onClick={() => onSelect(n.id)}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onSelect(n.id)}
      tabIndex={0}
      role="button"
      aria-pressed={selected}
      aria-label={`${n.id}, ${status.toLowerCase()}, term ${n.term}. Select to crash, restart or cut off.`}
    >
      {selected && <circle className="select-ring" cx={x} cy={y} r={NR + 16} />}
      <circle className="timer-track" cx={x} cy={y} r={NR + 8} />
      {timer > 0 && (
        <circle
          className="timer"
          cx={x}
          cy={y}
          r={NR + 8}
          strokeDasharray={`${C * timer} ${C}`}
          transform={`rotate(-90 ${x} ${y})`}
        />
      )}
      <circle className="disc" cx={x} cy={y} r={NR} style={{ "--term": termColor(n.term) } as CSSProperties} />
      <text className="num" x={x} y={y - 3}>
        {n.id.replace("node-", "")}
      </text>
      <text className="term" x={x} y={y + 17}>
        term {n.term}
      </text>
      <text className="label" x={x} y={ly}>
        {status}
      </text>
      {n.up && n.role !== "leader" && n.votedFor && n.role !== "candidate" && (
        <text className="sub" x={x} y={ly + 16}>
          voted for {n.votedFor}
        </text>
      )}
      {n.up && n.role === "leader" && (
        <text className="sub" x={x} y={ly + 16}>
          commit #{n.commit}
        </text>
      )}
    </g>
  );
}

function describe(s: ClusterState) {
  const up = s.nodes.filter((n) => n.up).length;
  return `Cluster of ${s.nodes.length} nodes, ${up} running. ${s.leader ? `${s.leader} is leader` : "No leader"} in term ${s.term}.`;
}
