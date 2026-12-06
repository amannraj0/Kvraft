import type { Snapshot } from "../api";
import { num } from "../format";

const W = 600;
const H = 150;
const PAD_L = 44;
const PAD_B = 22;
const PAD_T = 10;

function niceMax(v: number) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

function Chart({ values, unit, label, digits = 0 }: { values: number[]; unit: string; label: string; digits?: number }) {
  const max = niceMax(Math.max(...values, digits ? 1 : 10) * 1.1);
  const n = Math.max(values.length, 2);
  const pw = W - PAD_L;
  const ph = H - PAD_B - PAD_T;
  const x = (i: number) => PAD_L + (i / (n - 1)) * pw;
  const y = (v: number) => PAD_T + ph - (v / max) * ph;
  const line = values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
  const area = values.length > 1 ? `${line} L${x(values.length - 1)} ${PAD_T + ph} L${x(0)} ${PAD_T + ph} Z` : "";
  const grid = [0, 0.5, 1].map((f) => f * max);
  const last = values.at(-1);

  return (
    <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img"
      aria-label={`${label}: latest ${last === undefined ? "none" : num(Number(last.toFixed(digits)))} ${unit}, peak ${num(Number(Math.max(0, ...values).toFixed(digits)))} ${unit}`}>
      {grid.map((g) => (
        <g key={g}>
          <line className="chart-grid" x1={PAD_L} x2={W} y1={y(g)} y2={y(g)} />
          <text className="chart-axis" x={PAD_L - 8} y={y(g) + 4}>
            {num(Number(g.toFixed(digits)))}
          </text>
        </g>
      ))}
      <text className="chart-axis chart-axis-x" x={PAD_L} y={H - 4}>
        −{values.length}s
      </text>
      <text className="chart-axis chart-axis-x end" x={W} y={H - 4}>
        now
      </text>
      {area && <path className="chart-area" d={area} />}
      {line && <path className="chart-line" d={line} />}
      {last !== undefined && <circle className="chart-dot" cx={x(values.length - 1)} cy={y(last)} r={3.5} />}
    </svg>
  );
}

export function Charts({ snapshot }: { snapshot: Snapshot | null }) {
  const rates = (snapshot?.rateHistory ?? []).map((p) => p.rate);
  const lats = (snapshot?.latencyHistory ?? []).map((p) => p.ms);
  const peak = Math.max(0, ...rates);
  const sortedLat = [...lats].sort((a, b) => a - b);
  const p99 = sortedLat.length ? sortedLat[Math.min(sortedLat.length - 1, Math.floor(0.99 * sortedLat.length))]! : null;

  return (
    <section className="panel perf" aria-labelledby="perf-title">
      <h2 id="perf-title" className="visually-hidden">
        Performance
      </h2>
      <div className="chart-block">
        <div className="chart-head">
          <h3>Writes committed per second</h3>
          <p className="muted small">Peak {num(Math.round(peak))} in the last {rates.length}s</p>
        </div>
        <Chart values={rates} unit="writes/s" label="Writes committed per second" />
      </div>
      <div className="chart-block">
        <div className="chart-head">
          <h3>Linearizable read latency</h3>
          <p className="muted small">
            {p99 === null ? "Waiting for samples" : `p99 ${p99 < 10 ? p99.toFixed(1) : num(Math.round(p99))} ms, sampled every second`}
          </p>
        </div>
        <Chart values={lats} unit="ms" label="Read latency" digits={1} />
      </div>
    </section>
  );
}
