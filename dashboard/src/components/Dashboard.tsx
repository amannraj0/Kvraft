import { useState } from "react";
import { api, ApiError, type Session, type Snapshot } from "../api";
import { useCluster } from "../useCluster";
import { ClusterMap } from "./ClusterMap";
import { Kpis } from "./Kpis";
import { Charts } from "./Charts";
import { LoadTest } from "./LoadTest";
import { LogLadder } from "./LogLadder";
import { Events } from "./Events";
import { KeyExplorer } from "./KeyExplorer";

interface Props {
  session: Session;
  readOnly: boolean;
  canLoadTest: boolean;
  onSignOut: () => void;
  onExpired: () => void;
}

export function Dashboard({ session, readOnly, canLoadTest, onSignOut, onExpired }: Props) {
  const { snapshot, connection } = useCluster(onExpired);
  const guest = session.role === "guest";
  const [selected, setSelected] = useState<string | null>(null);

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <img src="/favicon.svg" alt="" width={24} height={24} />
          <span>KVRaft</span>
          <span className="crumb">Cluster overview</span>
        </div>
        <div className="topbar-right">
          <span className={`conn conn-${connection}`} role="status">
            {connection === "live" ? "Live" : connection === "retrying" ? "Reconnecting…" : "Connecting…"}
          </span>
          {readOnly && <span className="badge">Read-only</span>}
          {guest && <span className="badge">Guest</span>}
          <button className="btn ghost" onClick={onSignOut}>
            {guest ? "Leave" : "Sign out"}
          </button>
        </div>
      </header>

      <main className="content">
        <Headline snapshot={snapshot} />
        <Kpis snapshot={snapshot} />

        <div className="row-map">
          <section className="panel map-panel" aria-labelledby="map-title">
            <div className="panel-head">
              <h2 id="map-title">Cluster map</h2>
              <p className="muted small">
                Moving dots are log entries and heartbeats flowing from the leader.
                {session.isolate ? " Select a server to run a failure test." : ""}
              </p>
            </div>
            {snapshot ? (
              <ClusterMap
                snapshot={snapshot}
                selected={session.isolate ? selected : null}
                onSelect={session.isolate ? setSelected : undefined}
              />
            ) : (
              <div className="skeleton" style={{ height: 300 }} />
            )}
            {session.isolate && <FailureTest node={selected} max={guest ? 15 : 30} />}
          </section>
          <Charts snapshot={snapshot} />
        </div>

        {canLoadTest && <LoadTest state={snapshot?.loadTest} limits={session.limits} />}

        <section className="panel ladder-panel" aria-labelledby="log-title">
          <div className="panel-head">
            <h2 id="log-title">Replicated log</h2>
            <p className="muted small">
              The newest 40 log positions on each node. A follower that falls behind shows empty slots until the
              leader catches it up.
            </p>
          </div>
          {snapshot ? <LogLadder snapshot={snapshot} /> : <div className="skeleton" style={{ height: 180 }} />}
        </section>

        <div className="row-keys">
          <KeyExplorer
            readOnly={readOnly}
            writePrefix={session.writePrefix ?? ""}
            keyCount={snapshot?.nodes.find((n) => n.id === snapshot.leaderId)?.keyCount}
          />
          <Events events={snapshot?.events ?? []} />
        </div>
      </main>
    </div>
  );
}

function Headline({ snapshot }: { snapshot: Snapshot | null }) {
  if (!snapshot) {
    return (
      <section className="headline">
        <h1>Reading the cluster…</h1>
      </section>
    );
  }
  const { leaderId, nodesUp, nodesTotal, nodes, healthy } = snapshot;
  const leader = nodes.find((n) => n.id === leaderId);
  const down = nodes.filter((n) => !n.up).map((n) => n.id);
  const lagging = leader
    ? nodes.filter((n) => n.up && n.id !== leaderId && (n.lastLogIndex ?? 0) < (leader.commitIndex ?? 0))
    : [];

  let title: string;
  let detail: string;
  let tone: "ok" | "warn" | "bad";
  if (!leaderId) {
    const quorum = nodesUp * 2 > nodesTotal;
    title = quorum ? "Electing a new leader" : "Cluster unavailable";
    detail = quorum
      ? "The nodes are voting. Writes resume in about a second."
      : `Only ${nodesUp} of ${nodesTotal} nodes respond, which is not a majority. Writes are paused until more nodes are back.`;
    tone = quorum ? "warn" : "bad";
  } else if (down.length) {
    title = "Degraded, still serving";
    detail = `${down.join(" and ")} ${down.length === 1 ? "is" : "are"} unreachable. ${nodesUp} of ${nodesTotal} nodes are a majority, so reads and writes keep working.`;
    tone = healthy ? "warn" : "bad";
  } else if (lagging.length) {
    title = "Healthy";
    detail = `${lagging.map((n) => n.id).join(" and ")} ${lagging.length === 1 ? "is" : "are"} catching up on the log.`;
    tone = "ok";
  } else {
    title = "Healthy";
    detail = `All ${nodesTotal} nodes are up and hold the same committed log.`;
    tone = "ok";
  }
  return (
    <section className={`headline tone-${tone}`} aria-live="polite">
      <span className="status-dot" aria-hidden="true" />
      <div>
        <h1>{title}</h1>
        <p>{detail}</p>
      </div>
    </section>
  );
}

function FailureTest({ node, max }: { node: string | null; max: number }) {
  const [seconds, setSeconds] = useState(10);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "ok" | "err"; text: string } | null>(null);
  const run = async () => {
    if (!node) return;
    setBusy(true);
    setNote(null);
    try {
      await api.isolate(node, Math.min(seconds, max));
      setNote({ tone: "ok", text: `${node} is cut off for ${Math.min(seconds, max)}s. Watch the others elect a leader.` });
    } catch (e) {
      setNote({ tone: "err", text: e instanceof ApiError ? e.message : "Couldn't run the failure test" });
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="failure-test">
      <label htmlFor="ft-seconds" className="visually-hidden">
        Seconds
      </label>
      <select id="ft-seconds" value={seconds} onChange={(e) => setSeconds(Number(e.target.value))}>
        {[5, 10, 15, 30].filter((s) => s <= max).map((s) => (
          <option key={s} value={s}>
            {s} seconds
          </option>
        ))}
      </select>
      <button className="btn danger-solid" onClick={run} disabled={!node || busy}>
        {node ? `Cut ${node} off the network` : "Select a server first"}
      </button>
      {note && <p className={note.tone === "ok" ? "form-ok" : "form-error"} role={note.tone === "ok" ? "status" : "alert"}>{note.text}</p>}
    </div>
  );
}
