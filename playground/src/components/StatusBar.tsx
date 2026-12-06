import type { ClusterState } from "../types";

export function StatusBar({ state }: { state: ClusterState | null }) {
  const leader = state?.nodes.find((n) => n.id === state.leader);
  const up = state?.nodes.filter((n) => n.up).length ?? 0;
  const total = state?.nodes.length ?? 0;
  const quorum = up * 2 > total;
  const health = !state ? "Starting" : !state.leader ? (quorum ? "Electing a leader" : "No majority") : up < total || state.partitioned ? "Degraded" : "Healthy";
  const tone = !state ? "idle" : health === "Healthy" ? "ok" : health === "No majority" ? "bad" : "warn";
  const items = [
    { label: "Leader", value: state ? (state.leader ?? "None") : "—" },
    { label: "Term", value: state ? String(state.term) : "—" },
    { label: "Committed", value: leader ? `#${leader.commit}` : "—" },
    { label: "Nodes up", value: state ? `${up} of ${total}` : "—" },
    { label: "Message loss", value: state ? `${Math.round(state.loss * 100)}%` : "—" },
  ];
  return (
    <section className="statusbar" aria-label="Cluster status">
      <div className="status-inner">
        <div className={`health tone-${tone}`} role="status">
          <span className="health-dot" aria-hidden="true" />
          <div>
            <span className="health-label">Cluster</span>
            <strong>{health}</strong>
          </div>
        </div>
        <dl className="stats">
          {items.map((i) => (
            <div key={i.label}>
              <dt>{i.label}</dt>
              <dd>{i.value}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}
