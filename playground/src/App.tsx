import { useState } from "react";
import { usePlayground } from "./usePlayground";
import { ClusterCanvas } from "./components/ClusterCanvas";
import { LogView } from "./components/LogView";
import { ClientPanel, NetworkPanel, NodesPanel } from "./components/Controls";
import { Challenges } from "./components/Challenges";
import { DataPanel, Story } from "./components/Story";
import { Footer, Header } from "./components/Chrome";
import { StatusBar } from "./components/StatusBar";
import { HowItWorks } from "./components/HowItWorks";

export function App() {
  const { phase, progress, state, fatal, op, reset } = usePlayground();
  const [selected, setSelected] = useState<string | null>(null);
  const ready = phase === "ready" && state;

  return (
    <div className="page">
      <Header />
      <StatusBar state={ready ? state : null} />

      <main id="playground" className="app">
        <div className="page-title">
          <div>
            <h1>Raft consensus playground</h1>
            <p>
              Crash servers, split the network and write data. The real KVRaft code, compiled to WebAssembly, keeps
              every committed write and never returns stale reads.
            </p>
          </div>
        </div>

        {!ready ? (
          <Loading phase={phase} progress={progress} fatal={fatal} />
        ) : (
          <div className="workspace">
            <aside className="col col-left" aria-label="Controls">
              <ClientPanel op={op} />
              <NetworkPanel state={state} op={op} reset={reset} />
              <NodesPanel state={state} selected={selected} onSelect={setSelected} op={op} />
            </aside>

            <div className="col col-main">
              <section className="card canvas-card" aria-labelledby="cluster-title">
                <div className="card-head">
                  <div>
                    <h2 id="cluster-title">Cluster</h2>
                    <p className="muted small">Select a server to crash, restart or cut it off.</p>
                  </div>
                  <Legend />
                </div>
                <ClusterCanvas state={state} selected={selected} onSelect={setSelected} />
                <p className="muted small canvas-note">
                  The ring around a follower is its election timer: heartbeats from the leader reset it, and when it
                  runs out the follower starts an election.
                </p>
              </section>
              <section className="card" aria-labelledby="log-title">
                <div className="card-head">
                  <h2 id="log-title">Replicated logs</h2>
                </div>
                <LogView state={state} />
              </section>
            </div>

            <aside className="col col-right" aria-label="Guide and activity">
              <Challenges state={state} />
              <DataPanel state={state} />
              <Story state={state} />
            </aside>
          </div>
        )}
      </main>

      <HowItWorks />
      <Footer />
    </div>
  );
}

function Legend() {
  return (
    <ul className="legend" aria-label="Message types">
      <li><span className="dot dot-append" /> Log entries</li>
      <li><span className="dot dot-heartbeat" /> Heartbeat</li>
      <li><span className="dot dot-vote" /> Vote request</li>
      <li><span className="dot dot-lost" /> Lost</li>
    </ul>
  );
}

function Loading({ phase, progress, fatal }: { phase: string; progress: string; fatal: string }) {
  if (phase === "failed") {
    return (
      <section className="card loading" role="alert">
        <h2>The playground couldn't start</h2>
        <p className="muted">It needs a recent browser with WebAssembly (Chrome, Edge, Firefox or Safari from the last two years).</p>
        <p className="err small">{fatal}</p>
      </section>
    );
  }
  return (
    <section className="card loading" aria-busy="true">
      <div className="spinner" aria-hidden="true" />
      <h2>{progress}</h2>
      <p className="muted">The first visit downloads a Python runtime (about 4 MB compressed). After that your browser caches it.</p>
    </section>
  );
}
