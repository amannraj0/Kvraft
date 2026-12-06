export type Role = "leader" | "follower" | "candidate" | "crashed";

export interface LogEntry {
  index: number;
  term: number;
  committed: boolean;
  label: string;
}

export interface NodeState {
  id: string;
  up: boolean;
  role: Role;
  term: number;
  votedFor?: string | null;
  leaderId?: string | null;
  commit: number | null;
  lastIndex: number;
  applied?: number;
  timer?: number | null;
  isolated?: boolean;
  log: LogEntry[];
  keys?: number;
}

export interface Message {
  id: number;
  src: string;
  dst: string;
  kind: "heartbeat" | "append" | "vote" | "prevote" | "snap";
  outcome: "sent" | "lost";
  delay: number;
}

export interface StoryEvent {
  t: number;
  kind: string;
  text: string;
}

export interface ClusterState {
  nodes: NodeState[];
  leader: string | null;
  term: number;
  messages: Message[];
  events: StoryEvent[];
  data: Record<string, string>;
  partitioned: boolean;
  groups: Record<string, number>;
  loss: number;
}

export interface OpResult {
  ok: boolean;
  error?: string;
  leader?: string;
  ms?: number;
  found?: boolean;
  value?: string | null;
}
