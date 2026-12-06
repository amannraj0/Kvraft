import type { Snapshot } from "../api";
import { num } from "../format";

function duration(s: number) {
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

export function Kpis({ snapshot }: { snapshot: Snapshot | null }) {
  const s = snapshot;
  const leader = s?.nodes.find((n) => n.id === s.leaderId);
  const lat = s?.readLatencyMs;
  const tiles = [
    { label: "Leader", value: s ? (s.leaderId ?? "Electing…") : "—", sub: s ? `term ${num(s.term)}` : "", tone: s && !s.leaderId ? "warn" : "" },
    { label: "Nodes healthy", value: s ? `${s.nodesUp} / ${s.nodesTotal}` : "—", sub: s ? (s.nodesUp * 2 > s.nodesTotal ? "quorum held" : "quorum lost") : "", tone: s && s.nodesUp < s.nodesTotal ? (s.nodesUp * 2 > s.nodesTotal ? "warn" : "bad") : "" },
    { label: "Committed entries", value: num(leader?.commitIndex), sub: leader ? `${num(leader.keyCount)} keys stored` : "", tone: "" },
    { label: "Write throughput", value: s ? num(Math.round(s.commitRate)) : "—", sub: "entries / second", tone: "" },
    { label: "Read latency", value: lat == null ? "—" : lat < 10 ? lat.toFixed(1) : num(Math.round(lat)), sub: "ms, linearizable", tone: lat != null && lat > 200 ? "warn" : "" },
    { label: "Leader changes", value: s ? num(s.elections) : "—", sub: s ? `in ${duration(s.uptime)}` : "", tone: "" },
  ];
  return (
    <dl className="kpis">
      {tiles.map((t) => (
        <div key={t.label} className={`kpi ${t.tone ? `kpi-${t.tone}` : ""}`}>
          <dt>{t.label}</dt>
          <dd>
            <span className="kpi-value">{t.value}</span>
            <span className="kpi-sub">{t.sub}</span>
          </dd>
        </div>
      ))}
    </dl>
  );
}
