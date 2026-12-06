import { useEffect, useState } from "react";
import type { ClusterEvent } from "../api";
import { ago } from "../format";

export function Events({ events }: { events: ClusterEvent[] }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = window.setInterval(() => tick((x) => x + 1), 5000);
    return () => window.clearInterval(t);
  }, []);

  return (
    <section className="panel" aria-labelledby="ev-title">
      <h2 id="ev-title">Cluster events</h2>
      {events.length === 0 ? (
        <p className="muted">
          Nothing has happened since the dashboard started. Run a load test, or stop a node to watch the cluster
          elect a new leader.
        </p>
      ) : (
        <ol className="events">
          {events.slice(0, 12).map((e) => (
            <li key={`${e.t}-${e.text}`} className={`event event-${e.kind}`}>
              <span>{e.text}</span>
              <time dateTime={new Date(e.t * 1000).toISOString()}>{ago(e.t)}</time>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
