"""Authentication (mutual TLS) and authorization (role-based access control).

Identity is the Common Name of the caller's X.509 client certificate, which
was verified against the cluster CA during the TLS handshake:

    node-<n>    a cluster member      -> may call Raft RPCs and the KV API
    client-<x>  an application        -> KV reads and writes
    reader-<x>  a read-only consumer  -> Get, Scan and Status only
    admin-<x>   operations tooling    -> Admin RPCs (chaos testing) only

Additional checks that close impersonation holes:

* Raft RPCs are only accepted from node identities that are in the
  configured membership, and the sender must be the node it claims to be
  (`leader_id` / `candidate_id` must equal the certificate CN). A stolen
  *client* key therefore cannot forge leader traffic.
* A client's `client_id` must be its CN or start with "<CN>/". Without this,
  one client could send a huge sequence number under another client's id and
  make the duplicate-detection table silently discard that client's writes.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import grpc

from kvraft.config import SecurityConfig, TLSConfig


class Role(Enum):
    NODE = "node"
    CLIENT = "client"
    READER = "reader"
    ADMIN = "admin"


_KV_READ = {"/kvraft.v1.KV/Get", "/kvraft.v1.KV/Scan", "/kvraft.v1.KV/Status"}
_KV_WRITE = {"/kvraft.v1.KV/Put", "/kvraft.v1.KV/Delete", "/kvraft.v1.KV/CompareAndSwap"}
_RAFT = {"/kvraft.v1.Raft/RequestVote", "/kvraft.v1.Raft/AppendEntries", "/kvraft.v1.Raft/InstallSnapshot"}

POLICY: dict[str, frozenset[Role]] = {
    **{m: frozenset({Role.NODE, Role.CLIENT, Role.READER}) for m in _KV_READ},
    **{m: frozenset({Role.NODE, Role.CLIENT}) for m in _KV_WRITE},
    **{m: frozenset({Role.NODE}) for m in _RAFT},
    "/kvraft.v1.Admin/Isolate": frozenset({Role.ADMIN}),
}


@dataclass(frozen=True, slots=True)
class Identity:
    name: str
    role: Role


INSECURE_IDENTITY = Identity("insecure-dev", Role.NODE)


def role_for(cn: str, members: set[str]) -> Role | None:
    if cn.startswith("node-"):
        return Role.NODE if cn in members else None
    if cn.startswith("client-") and len(cn) > len("client-"):
        return Role.CLIENT
    if cn.startswith("reader-") and len(cn) > len("reader-"):
        return Role.READER
    if cn.startswith("admin-") and len(cn) > len("admin-"):
        return Role.ADMIN
    return None


def identity_from_context(
    context: grpc.aio.ServicerContext, members: set[str], insecure: bool
) -> Identity | None:
    if insecure:
        return INSECURE_IDENTITY
    auth = context.auth_context()
    names = auth.get("x509_common_name") or []
    if len(names) != 1:
        return None
    cn = names[0].decode("utf-8", errors="strict")
    role = role_for(cn, members)
    return Identity(cn, role) if role else None


def client_id_allowed(identity: Identity, client_id: str) -> bool:
    if identity is INSECURE_IDENTITY:
        return True
    return client_id == identity.name or client_id.startswith(identity.name + "/")


class TokenBucket:
    def __init__(self, rate: float, burst: int) -> None:
        self.rate, self.burst = rate, float(burst)
        self.tokens, self.updated = float(burst), time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


class AuthInterceptor(grpc.aio.ServerInterceptor):  # type: ignore[misc]
    """Authorizes every call before it reaches a servicer, and rate-limits
    client traffic per identity."""

    def __init__(
        self,
        members: set[str],
        security: SecurityConfig,
        observe: Callable[[str, str, float], None] | None = None,
    ) -> None:
        self.members = members
        self.sec = security
        self.buckets: dict[str, TokenBucket] = {}
        self.observe = observe

    async def intercept_service(
        self,
        continuation: Callable[[grpc.HandlerCallDetails], Awaitable[grpc.RpcMethodHandler]],
        details: grpc.HandlerCallDetails,
    ) -> grpc.RpcMethodHandler:
        handler = await continuation(details)
        method = details.method
        allowed = POLICY.get(method)
        if handler is None or allowed is None or handler.unary_unary is None:
            return _deny_handler(grpc.StatusCode.UNIMPLEMENTED, "unknown method")
        inner = handler.unary_unary

        async def guarded(request: Any, context: grpc.aio.ServicerContext) -> Any:
            ident = identity_from_context(context, self.members, self.sec.insecure)
            if ident is None or ident.role not in allowed:
                await context.abort(grpc.StatusCode.PERMISSION_DENIED, "caller not authorized for this RPC")
            assert ident is not None
            if ident.role is not Role.NODE and not self._allow(ident.name):
                await context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "rate limit exceeded")
            start = time.perf_counter()
            code = "OK"
            try:
                return await inner(request, context)
            except Exception:
                code = "ERROR"
                raise
            finally:
                if self.observe:
                    status = context.code()
                    if status is not None and status != grpc.StatusCode.OK:
                        code = status.name
                    self.observe(method, code, time.perf_counter() - start)

        return grpc.unary_unary_rpc_method_handler(
            guarded,
            request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer,
        )

    def _allow(self, name: str) -> bool:
        bucket = self.buckets.get(name)
        if bucket is None:
            if len(self.buckets) > 100_000:
                self.buckets.clear()  # bound memory; identities are CA-issued anyway
            bucket = self.buckets[name] = TokenBucket(self.sec.rate_limit_rps, self.sec.rate_limit_burst)
        return bucket.allow()


def _deny_handler(code: grpc.StatusCode, msg: str) -> grpc.RpcMethodHandler:
    async def deny(request: Any, context: grpc.aio.ServicerContext) -> Any:
        await context.abort(code, msg)

    return grpc.unary_unary_rpc_method_handler(deny)


# ---------------------------------------------------------------- credentials


def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def server_credentials(tls: TLSConfig) -> grpc.ServerCredentials:
    return grpc.ssl_server_credentials(
        [(_read(tls.key_file), _read(tls.cert_file))],
        root_certificates=_read(tls.ca_file),
        require_client_auth=True,
    )


def channel_credentials(tls: TLSConfig) -> grpc.ChannelCredentials:
    return grpc.ssl_channel_credentials(
        root_certificates=_read(tls.ca_file),
        private_key=_read(tls.key_file),
        certificate_chain=_read(tls.cert_file),
    )
