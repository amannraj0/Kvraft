"""Node configuration, loaded from a TOML file (see deploy/config/*.toml)."""

from __future__ import annotations

import ipaddress
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from kvraft.raft import RaftConfig
from kvraft.service import Limits


@dataclass(slots=True)
class TLSConfig:
    ca_file: str
    cert_file: str
    key_file: str


@dataclass(slots=True)
class SecurityConfig:
    tls: TLSConfig | None = None
    # Development only: plaintext, no authentication. Refused unless the
    # listen address is loopback, so it can never be exposed by accident.
    insecure: bool = False
    rate_limit_rps: float = 2000.0  # per client identity
    rate_limit_burst: int = 4000
    max_concurrent_rpcs: int = 1024
    max_message_bytes: int = 64 * 1024 * 1024


@dataclass(slots=True)
class NodeConfig:
    node_id: str
    listen: str  # host:port to bind
    peers: dict[str, str]  # node_id -> address, *including* this node
    data_dir: str
    security: SecurityConfig = field(default_factory=SecurityConfig)
    raft: RaftConfig = field(default_factory=RaftConfig)
    limits: Limits = field(default_factory=Limits)
    metrics_listen: str | None = "127.0.0.1:9100"
    fsync: bool = True
    # Address clients should use for each node, if different from the peer
    # address (e.g. behind NAT or Docker port mapping). Used for leader hints.
    client_addresses: dict[str, str] = field(default_factory=dict)

    def validate(self) -> None:
        if self.node_id not in self.peers:
            raise ValueError(f"peers must include this node ({self.node_id})")
        if not self.node_id.startswith("node-") or any(not p.startswith("node-") for p in self.peers):
            raise ValueError("node ids must start with 'node-' (they must match certificate CNs)")
        self.raft.validate()
        sec = self.security
        if sec.insecure:
            host = self.listen.rsplit(":", 1)[0].strip("[]")
            if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                raise ValueError("insecure mode may only listen on a loopback address")
        elif sec.tls is None:
            raise ValueError("[security.tls] is required (or set insecure = true for local development)")

    def client_address(self, node_id: str) -> str:
        return self.client_addresses.get(node_id) or self.peers.get(node_id, "")

    @property
    def other_peers(self) -> dict[str, str]:
        return {k: v for k, v in self.peers.items() if k != self.node_id}


def load_config(path: str | Path) -> NodeConfig:
    raw = tomllib.loads(Path(path).read_text())
    sec_raw = dict(raw.get("security", {}))
    tls_raw = sec_raw.pop("tls", None)
    security = SecurityConfig(tls=TLSConfig(**tls_raw) if tls_raw else None, **sec_raw)
    cfg = NodeConfig(
        node_id=raw["node_id"],
        listen=raw["listen"],
        peers=dict(raw["peers"]),
        data_dir=raw["data_dir"],
        security=security,
        raft=RaftConfig(**raw.get("raft", {})),
        limits=Limits(**raw.get("limits", {})),
        metrics_listen=raw.get("metrics_listen", "127.0.0.1:9100") or None,
        fsync=raw.get("fsync", True),
        client_addresses=dict(raw.get("client_addresses", {})),
    )
    cfg.validate()
    return cfg
