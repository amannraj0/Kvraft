import { useState } from "react";
import { api, ApiError, type LoadTestState } from "../api";
import { num } from "../format";

/** Generates real traffic against the cluster (keys under "loadtest:"). */
export function LoadTest({
  state,
  limits = { workers: 32, duration: 60 },
}: {
  state: LoadTestState | undefined;
  limits?: { workers: number; duration: number };
}) {
  const [workers, setWorkers] = useState(Math.min(16, limits.workers));
  const [duration, setDuration] = useState(Math.min(20, limits.duration));
  const [writes, setWrites] = useState(50);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const running = !!state?.running;
  const shown = running ? state : state?.last;

  const start = async () => {
    setBusy(true);
    setError("");
    try {
      await api.startLoad(duration, workers, writes / 100);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the load test");
    } finally {
      setBusy(false);
    }
  };
  const stop = async () => {
    setBusy(true);
    try {
      await api.stopLoad();
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel loadtest" aria-labelledby="lt-title">
      <div className="lt-intro">
        <h2 id="lt-title">Load test</h2>
        <p className="muted small">Send real traffic and watch the charts, log and latency respond. Uses keys under “loadtest:”.</p>
      </div>
      <div className="lt-controls">
        <Slider id="lt-workers" label="Clients" value={workers} min={1} max={limits.workers} onChange={setWorkers} disabled={running} />
        <Slider id="lt-duration" label="Duration" value={duration} min={5} max={limits.duration} step={5} suffix="s" onChange={setDuration} disabled={running} />
        <Slider id="lt-writes" label="Writes" value={writes} min={0} max={100} step={10} suffix="%" onChange={setWrites} disabled={running} />
        {running ? (
          <button className="btn danger-solid" onClick={stop} disabled={busy}>
            Stop load test
          </button>
        ) : (
          <button className="btn primary" onClick={start} disabled={busy}>
            Start load test
          </button>
        )}
      </div>
      <div className="lt-results" aria-live="polite">
        {shown ? (
          <>
            <Stat label={running ? "Ops / second" : "Last run, ops / second"} value={num(shown.opsPerSec)} />
            <Stat label="p50 latency" value={`${shown.p50Ms} ms`} />
            <Stat label="p99 latency" value={`${shown.p99Ms} ms`} />
            <Stat label="Errors" value={num(shown.errors)} tone={shown.errors ? "bad" : ""} />
          </>
        ) : (
          <p className="muted small">No runs yet.</p>
        )}
      </div>
      {running && state && (
        <div className="lt-progress" role="progressbar" aria-valuemin={0} aria-valuemax={state.duration} aria-valuenow={Math.round(state.elapsed)} aria-label="Load test progress">
          <span style={{ width: `${Math.min(100, (state.elapsed / state.duration) * 100)}%` }} />
        </div>
      )}
      {error && <p className="form-error" role="alert">{error}</p>}
    </section>
  );
}

function Slider(props: { id: string; label: string; value: number; min: number; max: number; step?: number; suffix?: string; disabled?: boolean; onChange: (v: number) => void }) {
  return (
    <div className="slider">
      <label htmlFor={props.id}>
        {props.label} <output htmlFor={props.id}>{props.value}{props.suffix ?? ""}</output>
      </label>
      <input id={props.id} type="range" min={props.min} max={props.max} step={props.step ?? 1} value={props.value} disabled={props.disabled}
        onChange={(e) => props.onChange(Number(e.target.value))} />
    </div>
  );
}

function Stat({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className={`lt-stat ${tone ? `tone-${tone}` : ""}`}>
      <span className="muted small">{label}</span>
      <strong>{value}</strong>
    </div>
  );
}
