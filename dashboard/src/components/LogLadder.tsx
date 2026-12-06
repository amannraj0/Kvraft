import type { CSSProperties } from "react";
import type { NodeView, Snapshot } from "../api";
import { num } from "../format";

const WINDOW = 40;

type Cell = "compacted" | "committed" | "pending" | "missing" | "unknown" | "future";

function cellState(n: NodeView, i: number, hi: number): Cell {
  if (i > hi) return "future"; // no node has this entry yet: an empty slot, not a missing one
  if (!n.up) return "unknown";
  if (i <= (n.snapshotIndex ?? 0)) return "compacted";
  if (i > (n.lastLogIndex ?? 0)) return "missing";
  return i <= (n.commitIndex ?? 0) ? "committed" : "pending";
}

const roleLabel: Record<string, string> = {
  leader: "Leader",
  follower: "Follower",
  candidate: "Candidate",
  unreachable: "Unreachable",
};

export function LogLadder({ snapshot }: { snapshot: Snapshot }) {
  const up = snapshot.nodes.filter((n) => n.up);
  const newest = Math.max(0, ...up.map((n) => n.lastLogIndex ?? 0));
  const hi = Math.max(WINDOW, newest);
  const lo = hi - WINDOW + 1;
  const leader = snapshot.nodes.find((n) => n.id === snapshot.leaderId);
  const commit = leader?.commitIndex ?? 0;
  const commitPos = commit >= lo ? (commit - lo + 1) / WINDOW : null;
  const indices = Array.from({ length: WINDOW }, (_, k) => lo + k);

  return (
    <div className="ladder" role="table" aria-label="Log entries per node">
      <div className="ladder-row ladder-header" role="row">
        <span role="columnheader">Node</span>
        <span role="columnheader">Role</span>
        <span role="columnheader" className="ladder-scale">
          <span>#{num(lo)}</span>
          <span>#{num(hi)}{newest < hi ? " (next)" : ""}</span>
        </span>
        <span role="columnheader" className="num">
          Last entry
        </span>
        <span role="columnheader" className="num">
          Committed
        </span>
        <span role="columnheader" className="num">
          Keys
        </span>
      </div>
      {snapshot.nodes.map((n) => (
        <div className={`ladder-row ${n.up ? "" : "is-down"}`} role="row" key={n.id}>
          <span role="cell" className="node-id">
            {n.id}
          </span>
          <span role="cell">
            <span className={`role role-${n.role}`}>{roleLabel[n.role] ?? n.role}</span>
          </span>
          <span role="cell" className="cells-wrap">
            <span className="cells" aria-label={`${n.id} has entries up to ${num(n.lastLogIndex)}`}>
              {indices.map((i) => (
                <span key={i} className={`cell cell-${cellState(n, i, newest)}`} />
              ))}
            </span>
          </span>
          <span role="cell" className="num">
            {n.up ? num(n.lastLogIndex) : "—"}
          </span>
          <span role="cell" className="num">
            {n.up ? num(n.commitIndex) : "—"}
          </span>
          <span role="cell" className="num">
            {n.up ? num(n.keyCount) : "—"}
          </span>
        </div>
      ))}
      {commitPos !== null && (
        <div className="commit-line" style={{ "--x": commitPos } as CSSProperties} aria-hidden="true">
          <span>commit #{num(commit)}</span>
        </div>
      )}
      <ul className="legend" aria-label="Legend">
        <li>
          <span className="cell cell-committed" /> Committed
        </li>
        <li>
          <span className="cell cell-pending" /> Stored, not yet committed
        </li>
        <li>
          <span className="cell cell-missing" /> Not received
        </li>
        <li>
          <span className="cell cell-compacted" /> In snapshot
        </li>
      </ul>
    </div>
  );
}
