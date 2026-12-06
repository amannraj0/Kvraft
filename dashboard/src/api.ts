// Thin, typed client for the dashboard's own backend. The browser never
// talks to the cluster and never holds credentials: the session lives in an
// HttpOnly cookie, and state-changing calls carry a CSRF token.

export type Role = "leader" | "follower" | "candidate" | "unreachable";

export interface NodeView {
  id: string;
  role: Role;
  up: boolean;
  term?: number;
  leaderId?: string | null;
  commitIndex?: number;
  lastApplied?: number;
  lastLogIndex?: number;
  snapshotIndex?: number;
  keyCount?: number;
}

export interface ClusterEvent {
  t: number;
  kind: "leader" | "noleader" | "down" | "up" | "load";
  text: string;
}

export interface LoadResult {
  ops: number;
  errors: number;
  opsPerSec: number;
  p50Ms: number;
  p99Ms: number;
  workers?: number;
  seconds?: number;
}

export interface LoadTestState extends LoadResult {
  available: boolean;
  running: boolean;
  elapsed: number;
  duration: number;
  workers: number;
  last: LoadResult | null;
}

export interface Snapshot {
  ts: number;
  term: number;
  leaderId: string | null;
  healthy: boolean;
  nodesUp: number;
  nodesTotal: number;
  commitRate: number;
  rateHistory: { t: number; rate: number }[];
  nodes: NodeView[];
  events: ClusterEvent[];
  readLatencyMs: number | null;
  latencyHistory: { t: number; ms: number }[];
  elections: number;
  uptime: number;
  loadTest?: LoadTestState;
}

export interface Session {
  authenticated: boolean;
  guestAvailable?: boolean;
  csrf?: string;
  role?: "admin" | "guest";
  readOnly?: boolean;
  loadTest?: boolean;
  isolate?: boolean;
  writePrefix?: string;
  limits?: { workers: number; duration: number };
}

export interface KeyEntry {
  key: string;
  size: number;
}

export interface KeyValue {
  found: boolean;
  key: string;
  value?: string;
  encoding?: "utf-8" | "base64";
  size?: number;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

let csrfToken = "";
export const setCsrf = (t: string | undefined) => {
  csrfToken = t ?? "";
};

async function request<T>(method: string, path: string, body?: unknown, okStatuses: number[] = []): Promise<T> {
  const headers: Record<string, string> = { accept: "application/json" };
  if (body !== undefined) headers["content-type"] = "application/json";
  if (method !== "GET") headers["x-csrf-token"] = csrfToken;
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
  } catch {
    throw new ApiError(0, "Can't reach the dashboard server. Check that it is running.");
  }
  const data = (await res.json().catch(() => ({}))) as { error?: string };
  if (!res.ok && !okStatuses.includes(res.status)) {
    throw new ApiError(res.status, data.error ?? `Request failed (${res.status})`);
  }
  return data as T;
}

export const api = {
  session: () => request<Session>("GET", "/api/session"),
  login: (password: string) => request<Session>("POST", "/api/login", { password }),
  loginGuest: () => request<Session>("POST", "/api/login", { guest: true }),
  isolate: (node: string, seconds: number) =>
    request<{ isolated: string; seconds: number }>("POST", "/api/chaos/isolate", { node, seconds }),
  logout: () => request<Session>("POST", "/api/logout", {}),
  cluster: () => request<Snapshot>("GET", "/api/cluster"),
  keys: (prefix: string, after = "", limit = 50) =>
    request<{ keys: KeyEntry[]; more: boolean }>(
      "GET",
      `/api/keys?${new URLSearchParams({ prefix, after, limit: String(limit) })}`,
    ),
  get: (key: string) => request<KeyValue>("GET", `/api/kv?${new URLSearchParams({ key })}`, undefined, [404]),
  put: (key: string, value: string) => request<{ saved: boolean }>("PUT", "/api/kv", { key, value }),
  cas: (key: string, expected: string | null, value: string) =>
    request<{ swapped: boolean }>("POST", "/api/kv/cas", { key, expected, value }),
  startLoad: (duration: number, workers: number, writeRatio: number) =>
    request<LoadTestState>("POST", "/api/loadtest", { duration, workers, writeRatio }),
  stopLoad: () => request<LoadTestState>("POST", "/api/loadtest/stop", {}),
  remove: (key: string) => request<{ deleted: boolean }>("POST", "/api/kv/delete", { key }),
};
