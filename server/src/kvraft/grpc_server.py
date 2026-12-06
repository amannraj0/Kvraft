"""gRPC plumbing: the Raft/KV servicers and the peer transport."""

from __future__ import annotations

import logging
import time

import grpc

from kvraft.config import NodeConfig
from kvraft.metrics import Metrics
from kvraft.raft import NotLeaderError, RaftNode
from kvraft.security import (
    AuthInterceptor,
    Identity,
    channel_credentials,
    client_id_allowed,
    identity_from_context,
    server_credentials,
)
from kvraft.service import KVService, ValidationError
from kvraft.v1 import kvraft_pb2 as pb
from kvraft.v1 import kvraft_pb2_grpc as pb_grpc

log = logging.getLogger(__name__)

LEADER_METADATA_KEY = "x-kvraft-leader"


class Isolation:
    """Chaos switch: while active, the node neither sends nor accepts any RPC,
    which looks to the rest of the cluster exactly like a network partition."""

    def __init__(self) -> None:
        self.until = 0.0

    def active(self) -> bool:
        return time.monotonic() < self.until

    def isolate(self, seconds: float) -> None:
        self.until = time.monotonic() + seconds


def _channel_options(cfg: NodeConfig) -> list[tuple[str, int | str]]:
    return [
        ("grpc.max_send_message_length", cfg.security.max_message_bytes),
        ("grpc.max_receive_message_length", cfg.security.max_message_bytes),
        ("grpc.keepalive_time_ms", 10_000),
        ("grpc.keepalive_timeout_ms", 5_000),
        ("grpc.http2.max_pings_without_data", 0),
    ]


# ---------------------------------------------------------------- transport


class GrpcTransport:
    """Outgoing Raft RPCs to peers, one long-lived channel per peer."""

    def __init__(self, cfg: NodeConfig, isolation: Isolation | None = None) -> None:
        self.cfg = cfg
        self.isolation = isolation or Isolation()
        self._stubs: dict[str, pb_grpc.RaftStub] = {}
        self._channels: list[grpc.aio.Channel] = []

    def _stub(self, peer: str) -> pb_grpc.RaftStub:
        stub = self._stubs.get(peer)
        if stub is None:
            addr = self.cfg.peers[peer]
            opts = _channel_options(self.cfg)
            if self.cfg.security.insecure:
                ch = grpc.aio.insecure_channel(addr, options=opts)
            else:
                assert self.cfg.security.tls is not None
                # Verify the peer's certificate is for the node we meant to reach.
                opts = [*opts, ("grpc.ssl_target_name_override", peer)]
                ch = grpc.aio.secure_channel(addr, channel_credentials(self.cfg.security.tls), options=opts)
            self._channels.append(ch)
            stub = self._stubs[peer] = pb_grpc.RaftStub(ch)
        return stub

    def _check(self) -> None:
        if self.isolation.active():
            raise ConnectionError("node is isolated (chaos test)")

    async def request_vote(self, peer: str, req: pb.RequestVoteRequest) -> pb.RequestVoteResponse:
        self._check()
        return await self._stub(peer).RequestVote(req, timeout=self.cfg.raft.rpc_timeout)

    async def append_entries(self, peer: str, req: pb.AppendEntriesRequest) -> pb.AppendEntriesResponse:
        self._check()
        return await self._stub(peer).AppendEntries(req, timeout=self.cfg.raft.rpc_timeout)

    async def install_snapshot(self, peer: str, req: pb.InstallSnapshotRequest) -> pb.InstallSnapshotResponse:
        self._check()
        return await self._stub(peer).InstallSnapshot(req, timeout=self.cfg.raft.rpc_timeout * 4)

    async def close(self) -> None:
        for ch in self._channels:
            await ch.close()


# ---------------------------------------------------------------- servicers


class RaftServicer(pb_grpc.RaftServicer):  # type: ignore[misc]
    def __init__(self, node: RaftNode, cfg: NodeConfig) -> None:
        self.node, self.cfg = node, cfg
        self.members = set(cfg.peers)

    async def _check_sender(self, context: grpc.aio.ServicerContext, claimed: str) -> None:
        ident = identity_from_context(context, self.members, self.cfg.security.insecure)
        if not self.cfg.security.insecure and (ident is None or ident.name != claimed):
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "sender does not match certificate")
        if claimed not in self.members or claimed == self.node.id:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, "sender is not a cluster member")

    async def RequestVote(
        self, request: pb.RequestVoteRequest, context: grpc.aio.ServicerContext
    ) -> pb.RequestVoteResponse:
        await self._check_sender(context, request.candidate_id)
        return self.node.handle_request_vote(request)

    async def AppendEntries(
        self, request: pb.AppendEntriesRequest, context: grpc.aio.ServicerContext
    ) -> pb.AppendEntriesResponse:
        await self._check_sender(context, request.leader_id)
        return self.node.handle_append_entries(request)

    async def InstallSnapshot(
        self, request: pb.InstallSnapshotRequest, context: grpc.aio.ServicerContext
    ) -> pb.InstallSnapshotResponse:
        await self._check_sender(context, request.leader_id)
        return self.node.handle_install_snapshot(request)


class KVServicer(pb_grpc.KVServicer):  # type: ignore[misc]
    def __init__(self, node: RaftNode, cfg: NodeConfig) -> None:
        self.node, self.cfg = node, cfg
        self.svc = KVService(node, cfg.limits)
        self.members = set(cfg.peers)

    def _identity(self, context: grpc.aio.ServicerContext) -> Identity | None:
        return identity_from_context(context, self.members, self.cfg.security.insecure)

    async def _check_client_id(self, context: grpc.aio.ServicerContext, client_id: str) -> None:
        ident = self._identity(context)
        if ident is None or not client_id_allowed(ident, client_id):
            await context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "client_id must be your certificate CN or start with '<CN>/'",
            )

    async def _run(self, context: grpc.aio.ServicerContext, coro):  # type: ignore[no-untyped-def]
        try:
            return await coro
        except NotLeaderError as e:
            addr = self.cfg.client_address(e.leader_id) if e.leader_id else ""
            if addr:
                context.set_trailing_metadata(((LEADER_METADATA_KEY, addr),))
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, "not the leader")
        except TimeoutError:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "request not committed in time; retry")
        except ValidationError as e:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(e))

    async def Get(self, request: pb.GetRequest, context: grpc.aio.ServicerContext) -> pb.GetResponse:
        return await self._run(context, self.svc.get(request))

    async def Put(self, request: pb.PutRequest, context: grpc.aio.ServicerContext) -> pb.PutResponse:
        await self._check_client_id(context, request.client_id)
        return await self._run(context, self.svc.put(request))

    async def Delete(self, request: pb.DeleteRequest, context: grpc.aio.ServicerContext) -> pb.DeleteResponse:
        await self._check_client_id(context, request.client_id)
        return await self._run(context, self.svc.delete(request))

    async def CompareAndSwap(
        self, request: pb.CompareAndSwapRequest, context: grpc.aio.ServicerContext
    ) -> pb.CompareAndSwapResponse:
        await self._check_client_id(context, request.client_id)
        return await self._run(context, self.svc.compare_and_swap(request))

    async def Scan(self, request: pb.ScanRequest, context: grpc.aio.ServicerContext) -> pb.ScanResponse:
        return await self._run(context, self.svc.scan(request))

    async def Status(self, request: pb.StatusRequest, context: grpc.aio.ServicerContext) -> pb.StatusResponse:
        n = self.node
        leader = n.leader_id or ""
        return pb.StatusResponse(
            node_id=n.id,
            role=n.role.value,
            term=n.current_term,
            leader_id=leader,
            leader_address=self.cfg.client_address(leader) if leader else "",
            commit_index=n.commit_index,
            last_applied=n.last_applied,
            last_log_index=n.last_index,
            snapshot_index=n.snap_index,
            key_count=len(n.sm.data),
        )


class AdminServicer(pb_grpc.AdminServicer):  # type: ignore[misc]
    def __init__(self, node: RaftNode, isolation: Isolation) -> None:
        self.node, self.isolation = node, isolation

    async def Isolate(
        self, request: pb.IsolateRequest, context: grpc.aio.ServicerContext
    ) -> pb.IsolateResponse:
        if not 1 <= request.seconds <= 30:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "seconds must be between 1 and 30")
        log.warning("chaos: isolating %s for %ds", self.node.id, request.seconds)
        self.isolation.isolate(request.seconds)
        return pb.IsolateResponse(node_id=self.node.id, seconds=request.seconds)


class IsolationInterceptor(grpc.aio.ServerInterceptor):  # type: ignore[misc]
    """While a node is isolated, refuse every RPC except Admin ones."""

    def __init__(self, isolation: Isolation) -> None:
        self.isolation = isolation

    async def intercept_service(self, continuation, details):  # type: ignore[no-untyped-def]
        handler = await continuation(details)
        if handler is None or details.method.startswith("/kvraft.v1.Admin/") or handler.unary_unary is None:
            return handler
        inner = handler.unary_unary

        async def guarded(request, context):  # type: ignore[no-untyped-def]
            if self.isolation.active():
                await context.abort(grpc.StatusCode.UNAVAILABLE, "node is isolated (chaos test)")
            return await inner(request, context)

        return grpc.unary_unary_rpc_method_handler(
            guarded,
            request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer,
        )


def build_server(
    node: RaftNode,
    cfg: NodeConfig,
    metrics: Metrics | None = None,
    isolation: Isolation | None = None,
) -> grpc.aio.Server:
    isolation = isolation or Isolation()
    interceptor = AuthInterceptor(
        set(cfg.peers), cfg.security, observe=metrics.observe_rpc if metrics else None
    )
    server = grpc.aio.server(
        # Auth runs first, so an isolated node still rejects unauthenticated callers.
        interceptors=[interceptor, IsolationInterceptor(isolation)],
        options=_channel_options(cfg),
        maximum_concurrent_rpcs=cfg.security.max_concurrent_rpcs,
    )
    pb_grpc.add_RaftServicer_to_server(RaftServicer(node, cfg), server)
    pb_grpc.add_KVServicer_to_server(KVServicer(node, cfg), server)
    pb_grpc.add_AdminServicer_to_server(AdminServicer(node, isolation), server)
    if cfg.security.insecure:
        log.warning("INSECURE MODE: no TLS, no authentication. Never use this outside local development.")
        server.add_insecure_port(cfg.listen)
    else:
        assert cfg.security.tls is not None
        server.add_secure_port(cfg.listen, server_credentials(cfg.security.tls))
    return server
