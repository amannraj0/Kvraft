import type { ClusterState } from "../types";

export function Story({ state }: { state: ClusterState }) {
  return (
    <section className="card story" aria-labelledby="story-title">
      <h2 id="story-title">What just happened</h2>
      <ol aria-live="polite">
        {state.events.slice(0, 30).map((e) => (
          <li key={`${e.t}-${e.text}`} className={`ev ev-${e.kind}`}>
            {e.text}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function DataPanel({ state }: { state: ClusterState }) {
  const entries = Object.entries(state.data);
  return (
    <section className="card" aria-labelledby="data-title">
      <h2 id="data-title">Stored data</h2>
      {!state.leader ? (
        <p className="muted small">No leader right now, so there is no up-to-date view of the data.</p>
      ) : entries.length === 0 ? (
        <p className="muted small">Nothing stored yet. Write a key to see it here.</p>
      ) : (
        <table className="data">
          <tbody>
            {entries.map(([k, v]) => (
              <tr key={k}>
                <th scope="row">{k}</th>
                <td>{v}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="muted small">As the leader's state machine sees it, after applying committed entries.</p>
    </section>
  );
}
