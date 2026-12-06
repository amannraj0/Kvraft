"""Prometheus metrics. Raft state is read at scrape time from the node, so
the consensus code carries no metrics calls on its hot paths."""

from __future__ import annotations

from collections.abc import Iterator

from prometheus_client import CollectorRegistry, Histogram, start_http_server
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector

from kvraft.raft import RaftNode, Role


class _RaftCollector(Collector):
    def __init__(self, node: RaftNode) -> None:
        self.node = node

    def collect(self) -> Iterator[GaugeMetricFamily | CounterMetricFamily]:
        n = self.node
        lbl = ["node"]
        gauges = {
            "kvraft_term": ("Current Raft term", n.current_term),
            "kvraft_is_leader": ("1 if this node is the leader", int(n.role is Role.LEADER)),
            "kvraft_commit_index": ("Highest committed log index", n.commit_index),
            "kvraft_last_applied": ("Highest log index applied to the state machine", n.last_applied),
            "kvraft_last_log_index": ("Last index in the local log", n.last_index),
            "kvraft_snapshot_index": ("Last index covered by the snapshot", n.snap_index),
            "kvraft_keys": ("Number of keys stored", len(n.sm.data)),
        }
        for name, (doc, val) in gauges.items():
            g = GaugeMetricFamily(name, doc, labels=lbl)
            g.add_metric([n.id], val)
            yield g
        c = n.counters
        counters = {
            "kvraft_elections_started": ("Elections started by this node", c.elections_started),
            "kvraft_leader_terms": ("Terms in which this node became leader", c.leader_terms),
            "kvraft_proposals": ("Commands proposed while leader", c.proposals),
            "kvraft_snapshots_taken": ("Snapshots taken locally", c.snapshots_taken),
            "kvraft_snapshots_installed": ("Snapshots installed from the leader", c.snapshots_installed),
            "kvraft_read_rounds": ("ReadIndex leadership-confirmation rounds", c.read_rounds),
        }
        for name, (doc, val) in counters.items():
            cm = CounterMetricFamily(name, doc, labels=lbl)
            cm.add_metric([n.id], val)
            yield cm
        if n.role is Role.LEADER:
            lag = GaugeMetricFamily(
                "kvraft_follower_lag_entries", "Entries a follower is behind", labels=["node", "peer"]
            )
            for p, m in n.match_index.items():
                lag.add_metric([n.id, p], n.last_index - m)
            yield lag


class Metrics:
    def __init__(self, node: RaftNode) -> None:
        self.registry = CollectorRegistry()
        self.registry.register(_RaftCollector(node))
        self.rpc_latency = Histogram(
            "kvraft_rpc_duration_seconds",
            "Server-side RPC latency",
            ["method", "code"],
            registry=self.registry,
            buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
        )

    def observe_rpc(self, method: str, code: str, seconds: float) -> None:
        self.rpc_latency.labels(method.rsplit("/", 1)[-1], code).observe(seconds)

    def serve(self, listen: str) -> None:
        host, port = listen.rsplit(":", 1)
        start_http_server(int(port), addr=host, registry=self.registry)
