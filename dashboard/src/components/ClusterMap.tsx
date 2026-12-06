import type React from "react";
import type { NodeView, Snapshot } from "../api";
import { num } from "../format";

const W = 420;
const H = 320;
const CX = W / 2;
const CY = H / 2 + 6;
const R = 112;
const NODE_R = 34;

function position(i: number, n: number) {
  const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
  return { x: CX + R * Math.cos(a), y: CY + R * Math.sin(a) };
}

/** Topology view: the leader streams entries to each reachable follower. */
export function ClusterMap({
  snapshot,
  selected,
  onSelect,
}: {
  snapshot: Snapshot;
  selected?: string | null;
  onSelect?: (id: string) => void;
}) {
  const nodes = snapshot.nodes;
  const leader = nodes.find((n) => n.id === snapshot.leaderId);
  const pos = new Map(nodes.map((n, i) => [n.id, position(i, nodes.length)]));
  const lp = leader ? pos.get(leader.id) : undefined;
  const busy = snapshot.commitRate > 0.5;

  return (
    <svg className="map" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={mapLabel(snapshot)}>
      <circle className="map-orbit" cx={CX} cy={CY} r={R} />
      {lp &&
        nodes
          .filter((n) => n.id !== leader!.id)
          .map((n) => {
            const p = pos.get(n.id)!;
            const path = `M${lp.x} ${lp.y} L${p.x} ${p.y}`;
            return (
              <g key={`edge-${n.id}`}>
                <path className={`map-edge ${n.up ? "" : "is-cut"}`} d={path} />
                {n.up &&
                  [0, 1, 2].map((k) => (
                    <circle key={k} className="map-packet" r={busy ? 4 : 3}>
                      <animateMotion
                        dur={busy ? "0.9s" : "1.8s"}
                        begin={`${(k * (busy ? 0.3 : 0.6)).toFixed(2)}s`}
                        repeatCount="indefinite"
                        path={path}
                        keyPoints="0.15;0.85"
                        keyTimes="0;1"
                        calcMode="linear"
                      />
                    </circle>
                  ))}
              </g>
            );
          })}
      {nodes.map((n) => {
        const p = pos.get(n.id)!;
        return (
          <NodeGlyph
            key={n.id}
            node={n}
            x={p.x}
            y={p.y}
            leaderCommit={leader?.commitIndex ?? 0}
            selected={selected === n.id}
            onSelect={onSelect}
          />
        );
      })}
    </svg>
  );
}

function NodeGlyph({
  node,
  x,
  y,
  leaderCommit,
  selected,
  onSelect,
}: {
  node: NodeView;
  x: number;
  y: number;
  leaderCommit: number;
  selected: boolean;
  onSelect?: (id: string) => void;
}) {
  const lag = node.up ? Math.max(0, leaderCommit - (node.lastLogIndex ?? 0)) : 0;
  const cls = !node.up ? "is-down" : node.role === "leader" ? "is-leader" : node.role === "candidate" ? "is-candidate" : "";
  // Nodes in the top half get their label to the side so it stays inside the view.
  const top = y < CY - 20;
  const lx = top ? x + NODE_R + 14 : x;
  const ty = top ? y - 4 : y + NODE_R + 20;
  return (
    <g
      className={`map-node ${cls} ${onSelect ? "is-clickable" : ""} ${selected ? "is-selected" : ""}`}
      {...(onSelect
        ? {
            onClick: () => onSelect(node.id),
            onKeyDown: (e: React.KeyboardEvent) => (e.key === "Enter" || e.key === " ") && onSelect(node.id),
            tabIndex: 0,
            role: "button",
            "aria-pressed": selected,
            "aria-label": `${node.id}: select to run a failure test`,
          }
        : {})}
    >
      {selected && <circle className="map-select" cx={x} cy={y} r={NODE_R + 12} />}
      {node.role === "leader" && node.up && <circle className="map-pulse" cx={x} cy={y} r={NODE_R} />}
      <circle className="map-disc" cx={x} cy={y} r={NODE_R} />
      <text className="map-id" x={x} y={y + 1}>
        {node.id.replace("node-", "")}
      </text>
      <text className={`map-role ${top ? "side" : ""}`} x={lx} y={ty}>
        {node.id}, {node.up ? node.role : "unreachable"}
      </text>
      <text className={`map-meta ${top ? "side" : ""}`} x={lx} y={ty + 16}>
        {!node.up ? "no response" : lag > 0 ? `${num(lag)} entries behind` : `commit ${num(node.commitIndex)}`}
      </text>
    </g>
  );
}

function mapLabel(s: Snapshot) {
  const up = s.nodes.filter((n) => n.up).map((n) => n.id);
  return `Cluster map: ${s.leaderId ?? "no leader"}${s.leaderId ? " is leader" : ""}; ${up.length} of ${s.nodes.length} nodes reachable.`;
}
