import type { CSSProperties } from "react";
import type { ClusterState } from "../types";
import { termColor } from "../colors";

const WIDTH = 14;

export function LogView({ state }: { state: ClusterState }) {
  const hi = Math.max(WIDTH, ...state.nodes.map((n) => n.lastIndex));
  const lo = hi - WIDTH + 1;
  const cols = Array.from({ length: WIDTH }, (_, k) => lo + k);
  return (
    <div className="logs" role="table" aria-label="Log of each node">
      <div className="log-row log-head" role="row">
        <span role="columnheader">Node</span>
        {cols.map((i) => (
          <span key={i} role="columnheader" className="log-idx">
            {i > 0 ? i : ""}
          </span>
        ))}
      </div>
      {state.nodes.map((n) => {
        const byIndex = new Map(n.log.map((e) => [e.index, e]));
        return (
          <div className={`log-row ${n.up ? "" : "is-down"}`} role="row" key={n.id}>
            <span role="rowheader" className="log-node">
              {n.id}
            </span>
            {cols.map((i) => {
              const e = byIndex.get(i);
              if (!e) return <span key={i} role="cell" className="entry empty" />;
              return (
                <span
                  key={i}
                  role="cell"
                  className={`entry ${e.committed ? "committed" : "uncommitted"}`}
                  style={{ "--term": termColor(e.term) } as CSSProperties}
                  title={`#${e.index}, term ${e.term}: ${e.label}${e.committed ? "" : " (not committed yet)"}`}
                >
                  {e.term}
                </span>
              );
            })}
          </div>
        );
      })}
      <p className="muted small log-note">
        Each square is a log entry; the number and colour show the term it was written in. Solid entries are
        committed (stored on a majority, so they can never be lost). Outlined entries are not committed yet and may be
        replaced by the leader.
      </p>
    </div>
  );
}
