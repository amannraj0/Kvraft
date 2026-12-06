import { useEffect, useRef, useState } from "react";
import type { Snapshot } from "./api";

export type Connection = "connecting" | "live" | "retrying";

/** Live cluster state over Server-Sent Events, reconnecting with backoff. */
export function useCluster(onExpired: () => void) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [connection, setConnection] = useState<Connection>("connecting");
  const expired = useRef(onExpired);
  expired.current = onExpired;

  useEffect(() => {
    let source: EventSource | null = null;
    let retry = 1000;
    let timer: number | undefined;
    let closed = false;

    const open = () => {
      source = new EventSource("/api/stream", { withCredentials: true });
      source.onmessage = (e) => {
        retry = 1000;
        setConnection("live");
        try {
          setSnapshot(JSON.parse(e.data) as Snapshot);
        } catch {
          /* ignore malformed frame */
        }
      };
      source.addEventListener("expired", () => {
        closed = true;
        source?.close();
        expired.current();
      });
      source.onerror = () => {
        source?.close();
        if (closed) return;
        setConnection("retrying");
        timer = window.setTimeout(open, retry);
        retry = Math.min(retry * 2, 15000);
      };
    };
    open();
    return () => {
      closed = true;
      source?.close();
      window.clearTimeout(timer);
    };
  }, []);

  return { snapshot, connection };
}
