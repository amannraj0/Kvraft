"""End-to-end tests over real gRPC with mutual TLS: the client library,
leader failover, and every authorization rule."""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import socket
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import grpc
import pytest

from kvraft.client import KVClient
from kvraft.config import NodeConfig, SecurityConfig, TLSConfig
from kvraft.grpc_server import GrpcTransport, Isolation, build_server
from kvraft.raft import RaftNode, Role
from kvraft.service import Limits
from kvraft.state_machine import KVStateMachine
from kvraft.storage import FileStorage
from kvraft.v1 import kvraft_pb2 as pb
from kvraft.v1 import kvraft_pb2_grpc as pb_grpc

from .sim import FAST

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl required")


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("certs")
    subprocess.run([str(ROOT / "scripts" / "gen-certs.sh"), str(d), "3"], check=True, capture_output=True)
    other = d / "evil"
    subprocess.run([str(ROOT / "scripts" / "gen-certs.sh"), str(other), "1"], check=True, capture_output=True)
    return d


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LiveNode:
    def __init__(self, cfg: NodeConfig) -> None:
        self.cfg = cfg
        self.node: RaftNode | None = None

    async def start(self) -> None:
        self.isolation = Isolation()
        self.transport = GrpcTransport(self.cfg, self.isolation)
        self.node = RaftNode(
            self.cfg.node_id,
            list(self.cfg.other_peers),
            self.transport,
            FileStorage(self.cfg.data_dir, fsync=False),
            KVStateMachine(),
            self.cfg.raft,
        )
        self.server = build_server(self.node, self.cfg, isolation=self.isolation)
        await self.server.start()
        await self.node.start()

    async def stop(self) -> None:
        await self.server.stop(grace=0)
        assert self.node is not None
        await self.node.stop()
        await self.transport.close()


@pytest.fixture
async def cluster(certs: Path, tmp_path: Path) -> AsyncIterator[list[LiveNode]]:
    peers = {f"node-{i}": f"127.0.0.1:{_free_port()}" for i in (1, 2, 3)}
    nodes = []
    for nid, addr in peers.items():
        tls = TLSConfig(str(certs / "ca.pem"), str(certs / f"{nid}.pem"), str(certs / f"{nid}.key"))
        cfg = NodeConfig(
            node_id=nid,
            listen=addr,
            peers=peers,
            data_dir=str(tmp_path / nid),
            security=SecurityConfig(tls=tls, rate_limit_rps=200, rate_limit_burst=50),
            raft=dataclasses.replace(FAST, rpc_timeout=0.5),
            limits=Limits(max_value_bytes=4096, request_timeout=2.0),
            metrics_listen=None,
        )
        cfg.validate()
        nodes.append(LiveNode(cfg))
    for n in nodes:
        await n.start()
    yield nodes
    for n in nodes:
        if n.node is not None and n.node._running:
            await n.stop()


def _addrs(nodes: list[LiveNode]) -> list[str]:
    return [n.cfg.listen for n in nodes]


def _client(certs: Path, nodes: list[LiveNode], name: str = "client-admin", **kw: object) -> KVClient:
    return KVClient(
        _addrs(nodes),
        ca=(certs / "ca.pem").read_bytes(),
        cert=(certs / f"{name}.pem").read_bytes(),
        key=(certs / f"{name}.key").read_bytes(),
        **kw,
    )  # type: ignore[arg-type]


async def _leader(nodes: list[LiveNode]) -> LiveNode:
    for _ in range(200):
        for n in nodes:
            if n.node and n.node._running and n.node.role is Role.LEADER:
                return n
        await asyncio.sleep(0.02)
    raise AssertionError("no leader")


async def test_crud_and_failover(certs: Path, cluster: list[LiveNode]) -> None:
    async with _client(certs, cluster) as c:
        assert await c.put("greeting", b"hello") is None
        assert await c.get("greeting") == b"hello"
        assert await c.put("greeting", b"hi") == b"hello"
        assert await c.compare_and_swap("greeting", b"hi", b"hey")
        assert not await c.compare_and_swap("greeting", b"wrong", b"x")
        assert await c.compare_and_swap("lock", None, b"owner-1")
        assert await c.delete("lock") and not await c.delete("lock")

        old = await _leader(cluster)
        await old.stop()  # kill the leader
        assert await c.get("greeting") == b"hey"  # client fails over transparently
        await c.put("after-failover", b"ok")
        assert await c.get("after-failover") == b"ok"


async def test_concurrent_writes_from_one_client_all_apply(certs: Path, cluster: list[LiveNode]) -> None:
    async with _client(certs, cluster) as c:
        await asyncio.gather(*(c.put(f"k{i}", b"%d" % i) for i in range(30)))
        values = await asyncio.gather(*(c.get(f"k{i}") for i in range(30)))
        assert values == [b"%d" % i for i in range(30)]


async def test_scan_lists_keys_in_order_with_paging(certs: Path, cluster: list[LiveNode]) -> None:
    async with _client(certs, cluster) as c:
        for k in ["user:3", "user:1", "order:9", "user:2"]:
            await c.put(k, b"x" * len(k))
        keys, more = await c.scan(prefix="user:", limit=2)
        assert keys == [("user:1", 6), ("user:2", 6)] and more
        keys, more = await c.scan(prefix="user:", start_after="user:2", limit=2)
        assert keys == [("user:3", 6)] and not more
    async with _client(certs, cluster, "reader-dashboard") as reader:
        assert len((await reader.scan())[0]) == 4


async def test_reader_role_is_read_only(certs: Path, cluster: list[LiveNode]) -> None:
    async with _client(certs, cluster) as admin:
        await admin.put("k", b"v")
    async with _client(certs, cluster, "reader-dashboard") as reader:
        assert await reader.get("k") == b"v"
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await reader.put("k", b"hacked")
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED


async def test_client_cannot_use_another_clients_session(certs: Path, cluster: list[LiveNode]) -> None:
    leader = await _leader(cluster)
    async with _client(certs, cluster) as c:
        stub = c._stub(leader.cfg.listen)
        bad = pb.PutRequest(client_id="client-victim/123", sequence=10**9, key="k", value=b"v")
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await stub.Put(bad, timeout=2)
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED


def _raw_channel(certs: Path, addr: str, name: str, ca_dir: Path | None = None) -> grpc.aio.Channel:
    ca_dir = ca_dir or certs
    creds = grpc.ssl_channel_credentials(
        (certs / "ca.pem").read_bytes(),
        (ca_dir / f"{name}.key").read_bytes(),
        (ca_dir / f"{name}.pem").read_bytes(),
    )
    return grpc.aio.secure_channel(addr, creds, options=[("grpc.ssl_target_name_override", "localhost")])


async def test_clients_cannot_call_raft_rpcs(certs: Path, cluster: list[LiveNode]) -> None:
    async with _raw_channel(certs, cluster[0].cfg.listen, "client-admin") as ch:
        forged = pb.AppendEntriesRequest(term=10**6, leader_id="node-2")
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await pb_grpc.RaftStub(ch).AppendEntries(forged, timeout=2)
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert cluster[0].node is not None and cluster[0].node.current_term < 10**6


async def test_node_cannot_impersonate_another_node(certs: Path, cluster: list[LiveNode]) -> None:
    async with _raw_channel(certs, cluster[0].cfg.listen, "node-3") as ch:
        forged = pb.RequestVoteRequest(
            term=10**6, candidate_id="node-2", last_log_index=10**9, last_log_term=10**6
        )
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await pb_grpc.RaftStub(ch).RequestVote(forged, timeout=2)
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED


async def test_untrusted_ca_is_rejected(certs: Path, cluster: list[LiveNode]) -> None:
    async with _raw_channel(certs, cluster[0].cfg.listen, "client-admin", ca_dir=certs / "evil") as ch:
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await pb_grpc.KVStub(ch).Status(pb.StatusRequest(), timeout=2)
        assert e.value.code() == grpc.StatusCode.UNAVAILABLE  # TLS handshake fails


async def test_no_client_certificate_is_rejected(certs: Path, cluster: list[LiveNode]) -> None:
    creds = grpc.ssl_channel_credentials((certs / "ca.pem").read_bytes())
    async with grpc.aio.secure_channel(
        cluster[0].cfg.listen, creds, options=[("grpc.ssl_target_name_override", "localhost")]
    ) as ch:
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await pb_grpc.KVStub(ch).Status(pb.StatusRequest(), timeout=2)
        assert e.value.code() == grpc.StatusCode.UNAVAILABLE


async def test_plaintext_is_rejected(cluster: list[LiveNode]) -> None:
    async with grpc.aio.insecure_channel(cluster[0].cfg.listen) as ch:
        with pytest.raises(grpc.aio.AioRpcError):
            await pb_grpc.KVStub(ch).Status(pb.StatusRequest(), timeout=2)


async def test_input_limits_enforced(certs: Path, cluster: list[LiveNode]) -> None:
    async with _client(certs, cluster) as c:
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await c.put("big", b"x" * 5000)
        assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await c.put("", b"x")
        assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT


async def test_rate_limit(certs: Path, cluster: list[LiveNode]) -> None:
    leader = await _leader(cluster)
    async with _raw_channel(certs, leader.cfg.listen, "reader-dashboard") as ch:
        stub = pb_grpc.KVStub(ch)
        codes = []
        for _ in range(120):
            try:
                await stub.Status(pb.StatusRequest(), timeout=2)
                codes.append("OK")
            except grpc.aio.AioRpcError as e:
                codes.append(e.code().name)
        assert "RESOURCE_EXHAUSTED" in codes and codes[0] == "OK"


def test_insecure_mode_refuses_non_loopback() -> None:
    cfg = NodeConfig(
        node_id="node-1",
        listen="0.0.0.0:7001",
        peers={"node-1": "x:1"},
        data_dir="/tmp/x",
        security=SecurityConfig(insecure=True),
    )
    with pytest.raises(ValueError, match="loopback"):
        cfg.validate()
    with pytest.raises(ValueError, match="tls"):
        dataclasses.replace(cfg, security=SecurityConfig()).validate()


async def test_admin_can_isolate_a_node_and_cluster_fails_over(certs: Path, cluster: list[LiveNode]) -> None:
    leader = await _leader(cluster)
    async with _client(certs, cluster) as c:
        await c.put("k", b"before")
        with pytest.raises(grpc.aio.AioRpcError) as e:  # a normal client may not run chaos tests
            await c.isolate(leader.cfg.listen, 2)
        assert e.value.code() == grpc.StatusCode.PERMISSION_DENIED
    async with _client(certs, cluster, "admin-dashboard") as admin:
        with pytest.raises(grpc.aio.AioRpcError) as e:
            await admin.isolate(leader.cfg.listen, 999)
        assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT
        r = await admin.isolate(leader.cfg.listen, 2)
        assert r.node_id == leader.cfg.node_id
        with pytest.raises(grpc.aio.AioRpcError):  # admins can't use the data API
            await admin.get("k")
    async with _client(certs, cluster) as c:
        await c.put("k", b"during")  # the other two nodes elect a new leader
        new = await _leader([n for n in cluster if n is not leader])
        assert new is not leader
        await asyncio.sleep(2.5)  # isolation expires; the old leader rejoins and catches up
        assert await c.get("k") == b"during"
