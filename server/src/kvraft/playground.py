"""Interactive Raft playground for the browser.

Runs a real KVRaft cluster (the same RaftNode, state machine and client
logic as the server) inside one process over the simulated network, slowed
down so people can watch elections and replication. The web playground
drives it through Pyodide (Python compiled to WebAssembly); every method the
page calls is async so it runs on Pyodide's event loop.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections import deque
from typing import Any

from kvraft.raft import NotLeaderError, RaftConfig, RaftNode, Role
from kvraft.service import KVService, Limits, ValidationError
from kvraft.simulation import SimNetwork, SimTransport
from kvraft.state_machine import KVStateMachine
from kvraft.storage import MemoryStorage
from kvraft.v1 import kvraft_pb2 as pb

SLOW = RaftConfig(
    election_timeout_min=1.6,
    election_timeout_max=3.2,
    heartbeat_interval=0.7,
    rpc_timeout=1.4,
    max_entries_per_append=16,
    snapshot_threshold=100_000,
)
LOG_TAIL = 14


class Playground:
    def __init__(self, size: int = 5, seed: int | None = None) -> None:
        if not 3 <= size <= 7:
            raise ValueError("cluster size must be between 3 and 7")
        self.rng = random.Random(seed)  # noqa: S311  # nosec B311
        self.ids = [f"node-{i}" for i in range(1, size + 1)]
        self.net = SimNetwork(self.rng, min_delay=0.18, max_delay=0.42)
        self.net.on_message = self._on_message
        self.storages = {i: MemoryStorage() for i in self.ids}
        self.messages: deque[dict[str, Any]] = deque(maxlen=400)
        self.events: deque[dict[str, Any]] = deque(maxlen=80)
        self._msg_id = 0
        self._prev: dict[str, tuple[str, int, bool]] = {}
        self._seq = 0
        self._client = f"playground-{self.rng.randrange(1 << 30):x}"

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        for nid in self.ids:
            await self._boot(nid)
        self._event(
            "info", f"Started a {len(self.ids)}-node cluster. Every node begins as a follower in term 0."
        )

    async def stop(self) -> None:
        for nid in self.ids:
            node = self.net.nodes.get(nid)
            if node is not None:
                self.net.nodes[nid] = None
                await node.stop(flush=False)

    async def _boot(self, nid: str) -> None:
        node = RaftNode(
            nid,
            [p for p in self.ids if p != nid],
            SimTransport(self.net, nid),
            self.storages[nid],
            KVStateMachine(),
            SLOW,
            rng=random.Random(self.rng.random()),  # noqa: S311  # nosec B311
        )
        self.net.nodes[nid] = node
        await node.start()

    async def crash(self, nid: str) -> None:
        node = self.net.nodes.get(nid)
        if node is None:
            return
        was_leader = node.role is Role.LEADER
        self.net.nodes[nid] = None
        await node.stop(flush=False)
        self._event(
            "crash",
            f"{nid} crashed."
            + (
                " It was the leader, so the others will notice the missing heartbeats and hold an election."
                if was_leader
                else ""
            ),
        )

    async def restart(self, nid: str) -> None:
        if self.net.nodes.get(nid) is not None:
            return
        await self._boot(nid)
        self._event(
            "restart",
            f"{nid} restarted from its saved term, vote and log. The leader will bring its log up to date.",
        )

    async def isolate(self, nid: str) -> None:
        self.net.partition([nid], [i for i in self.ids if i != nid])
        self._event(
            "partition",
            f"{nid} is cut off from the network. It can't reach a majority, so it can't "
            "lead or commit anything.",
        )

    async def split(self) -> None:
        """Split into a minority and a majority side. Crashed nodes go to the
        minority side first, so the majority side can still elect a leader."""
        up = [i for i in self.ids if self.net.nodes.get(i) is not None]
        down = [i for i in self.ids if self.net.nodes.get(i) is None]
        self.rng.shuffle(up)
        n_minority = (len(self.ids) - 1) // 2
        minority = (down + up)[:n_minority]
        majority = [i for i in self.ids if i not in minority]
        minority, majority = sorted(minority), sorted(majority)
        self.net.partition(minority, majority)
        running = sum(1 for i in majority if self.net.nodes.get(i) is not None)
        note = (
            f"Only the side with a majority ({len(majority)} of {len(self.ids)}) can elect a leader "
            "and commit."
            if running * 2 > len(self.ids)
            else "Neither side has a majority of running nodes, so nothing can be committed until "
            "you heal it."
        )
        self._event("partition", f"Network split: {', '.join(minority)} | {', '.join(majority)}. {note}")

    async def heal(self) -> None:
        self.net.heal()
        self._event("heal", "The network is healed. Every node can reach every other node again.")

    async def set_loss(self, rate: float) -> None:
        self.net.drop_rate = max(0.0, min(0.5, float(rate)))
        self._event("info", f"Message loss set to {round(self.net.drop_rate * 100)}%.")

    # ------------------------------------------------------------ client

    def _leader(self) -> RaftNode | None:
        leaders = [n for n in self.net.nodes.values() if n is not None and n.role is Role.LEADER]
        reachable = [n for n in leaders if self._has_majority(n.id)]
        pool = reachable or leaders
        return max(pool, key=lambda n: n.current_term) if pool else None

    def _has_majority(self, nid: str) -> bool:
        up = [i for i in self.ids if self.net.nodes.get(i) is not None and self.net.connected(nid, i)]
        return len(up) * 2 > len(self.ids)

    async def put(self, key: str, value: str) -> str:
        self._seq += 1
        req = pb.PutRequest(client_id=self._client, sequence=self._seq, key=key, value=value.encode())
        t0 = time.monotonic()
        deadline = t0 + 8.0
        while time.monotonic() < deadline:
            leader = self._leader()
            if leader is not None:
                try:
                    await KVService(leader, Limits(request_timeout=3.0)).put(req)
                    ms = round((time.monotonic() - t0) * 1000)
                    self._event(
                        "write",
                        f"Wrote {key}={value}. {leader.id} replicated it and committed it once a "
                        f"majority had stored it ({ms} ms).",
                    )
                    return json.dumps({"ok": True, "leader": leader.id, "ms": ms})
                except ValidationError as e:
                    return json.dumps({"ok": False, "error": str(e)})
                except (NotLeaderError, TimeoutError):
                    pass
            await asyncio.sleep(0.25)
        self._event(
            "error",
            f"Write {key}={value} timed out: no leader could reach a majority. It will not be "
            "lost if it was stored; the client may retry it safely.",
        )
        return json.dumps(
            {
                "ok": False,
                "error": "No leader with a majority right now. Heal the network or "
                "restart nodes, then try again.",
            }
        )

    async def get(self, key: str) -> str:
        leader = self._leader()
        if leader is None:
            return json.dumps(
                {"ok": False, "error": "No leader right now, so a linearizable read isn't possible."}
            )
        try:
            r = await KVService(leader, Limits(request_timeout=3.0)).get(pb.GetRequest(key=key))
        except (NotLeaderError, TimeoutError):
            return json.dumps(
                {
                    "ok": False,
                    "error": f"{leader.id} could not confirm it is still leader (no "
                    "majority answered), so it refused to answer rather than "
                    "risk returning stale data.",
                }
            )
        except ValidationError as e:
            return json.dumps({"ok": False, "error": str(e)})
        value = r.value.decode(errors="replace") if r.found else None
        self._event(
            "read",
            f"Read {key} from {leader.id} after confirming leadership with a majority: "
            f"{value if value is not None else 'not found'}.",
        )
        return json.dumps({"ok": True, "found": r.found, "value": value, "leader": leader.id})

    # ------------------------------------------------------------ observation

    def _on_message(self, src: str, dst: str, kind: str, outcome: str, delay: float) -> None:
        self._msg_id += 1
        self.messages.append(
            {
                "id": self._msg_id,
                "src": src,
                "dst": dst,
                "kind": kind,
                "outcome": outcome,
                "delay": round(delay, 3),
            }
        )

    def _event(self, kind: str, text: str) -> None:
        self.events.appendleft({"t": time.time(), "kind": kind, "text": text})

    def _narrate(self, nodes: list[dict[str, Any]]) -> None:
        for n in nodes:
            prev = self._prev.get(n["id"])
            cur = (n["role"], n["term"], n["up"])
            self._prev[n["id"]] = cur
            if prev is None or not n["up"] or prev == cur:
                continue
            role, term, _ = prev
            if n["role"] == "candidate" and (role != "candidate" or term != n["term"]):
                self._event(
                    "election",
                    f"{n['id']} heard no heartbeat before its timer ran out. A majority "
                    f"agreed in a pre-vote, so it started an election for term {n['term']}.",
                )
            elif n["role"] == "leader" and role != "leader":
                self._event(
                    "leader",
                    f"{n['id']} won term {n['term']} with votes from a majority and now sends "
                    "heartbeats to everyone.",
                )
            elif role == "leader" and n["role"] != "leader":
                self._event(
                    "stepdown",
                    f"{n['id']} stepped down: it saw a newer term or lost contact with a majority.",
                )

    async def state(self) -> str:
        loop = asyncio.get_running_loop()
        now = loop.time()
        nodes: list[dict[str, Any]] = []
        for nid in self.ids:
            node = self.net.nodes.get(nid)
            if node is None:
                st = self.storages[nid]
                nodes.append(
                    {
                        "id": nid,
                        "up": False,
                        "role": "crashed",
                        "term": st.term,
                        "lastIndex": st.first_index - 1 + len(st.entries),
                        "commit": None,
                        "log": [],
                    }
                )
                continue
            log = []
            for idx in range(max(node.snap_index + 1, node.last_index - LOG_TAIL + 1), node.last_index + 1):
                e = node._entry(idx)
                log.append(
                    {
                        "index": idx,
                        "term": e.term,
                        "committed": idx <= node.commit_index,
                        "label": _label(e.command),
                    }
                )
            remaining = None
            if node.role is not Role.LEADER:
                remaining = max(0.0, node._election_deadline - now) / node.cfg.election_timeout_max
            nodes.append(
                {
                    "id": nid,
                    "up": True,
                    "role": node.role.value,
                    "term": node.current_term,
                    "votedFor": node.voted_for,
                    "leaderId": node.leader_id,
                    "commit": node.commit_index,
                    "lastIndex": node.last_index,
                    "applied": node.last_applied,
                    "timer": remaining,
                    "isolated": bool(self.net.groups) and not self._has_majority(nid),
                    "log": log,
                    "keys": len(node.sm.data),
                }
            )
        self._narrate(nodes)
        leader = self._leader()
        msgs = list(self.messages)
        self.messages.clear()
        data = dict(sorted(leader.sm.data.items())[:24]) if leader else {}
        return json.dumps(
            {
                "nodes": nodes,
                "leader": leader.id if leader else None,
                "term": max((n["term"] for n in nodes), default=0),
                "messages": msgs,
                "events": list(self.events)[:40],
                "data": {k: v.decode(errors="replace") for k, v in data.items()},
                "partitioned": bool(self.net.groups),
                "groups": self.net.groups,
                "loss": self.net.drop_rate,
            }
        )


def _label(raw: bytes) -> str:
    if not raw:
        return "no-op"
    try:
        cmd = pb.Command.FromString(raw)
    except Exception:  # noqa: BLE001
        return "?"
    op = cmd.WhichOneof("op")
    if op == "put":
        return f"{cmd.put.key}={cmd.put.value.decode(errors='replace')[:12]}"
    if op == "delete":
        return f"del {cmd.delete.key}"
    return op or "?"
