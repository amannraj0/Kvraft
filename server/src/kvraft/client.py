"""Python client library and `kvraft-cli` command.

The client finds the leader (following the server's leader hint), retries
on failures with exponential backoff and jitter, and reuses the same
(client_id, sequence) for retries so every write is applied exactly once.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import uuid
from collections.abc import Awaitable, Callable
from typing import TypeVar

import grpc

from kvraft.v1 import kvraft_pb2 as pb
from kvraft.v1 import kvraft_pb2_grpc as pb_grpc

T = TypeVar("T")
LEADER_KEY = "x-kvraft-leader"
_RETRYABLE = {
    grpc.StatusCode.UNAVAILABLE,
    grpc.StatusCode.FAILED_PRECONDITION,
    grpc.StatusCode.DEADLINE_EXCEEDED,
    grpc.StatusCode.RESOURCE_EXHAUSTED,
}


def common_name(cert_pem: bytes) -> str:
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("install kvraft[client] (needs 'cryptography') or pass identity=") from e

    cert = x509.load_pem_x509_certificate(cert_pem)
    return str(cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value)


class KVClient:
    def __init__(
        self,
        addresses: list[str],
        *,
        ca: bytes | None = None,
        cert: bytes | None = None,
        key: bytes | None = None,
        identity: str | None = None,
        timeout: float = 3.0,
        max_attempts: int = 10,
    ) -> None:
        if not addresses:
            raise ValueError("at least one server address is required")
        self.addresses = list(addresses)
        self._creds = grpc.ssl_channel_credentials(ca, key, cert) if ca else None
        if identity is None:
            identity = common_name(cert) if cert else "insecure-dev"
        # Unique per process so two clients with the same certificate don't share a session.
        self.client_id = f"{identity}/{uuid.uuid4().hex[:12]}"
        self.seq = 0
        self.timeout = timeout
        self.max_attempts = max_attempts
        self._stubs: dict[str, pb_grpc.KVStub] = {}
        self._chans: dict[str, grpc.aio.Channel] = {}
        self._leader: str | None = None
        # Duplicate detection assumes one outstanding write per client_id
        # (sequence numbers are applied in order). Writes from concurrent
        # tasks are therefore serialized; use several KVClients for parallelism.
        self._write_lock = asyncio.Lock()

    def _channel(self, addr: str) -> grpc.aio.Channel:
        ch = self._chans.get(addr)
        if ch is None:
            if self._creds:
                host = addr.rsplit(":", 1)[0]
                opts = [("grpc.ssl_target_name_override", host)] if host else []
                ch = grpc.aio.secure_channel(addr, self._creds, options=opts)
            else:
                ch = grpc.aio.insecure_channel(addr)
            self._chans[addr] = ch
        return ch

    def _stub(self, addr: str) -> pb_grpc.KVStub:
        if addr not in self._stubs:
            self._stubs[addr] = pb_grpc.KVStub(self._channel(addr))
        return self._stubs[addr]

    async def close(self) -> None:
        for ch in self._chans.values():
            await ch.close()
        self._chans.clear()
        self._stubs.clear()

    async def __aenter__(self) -> KVClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def _call(self, fn: Callable[[pb_grpc.KVStub], Awaitable[T]]) -> T:
        delay = 0.05
        last: grpc.aio.AioRpcError | None = None
        tried = 0
        while tried < self.max_attempts:
            addr = self._leader or self.addresses[tried % len(self.addresses)]
            tried += 1
            try:
                result = await fn(self._stub(addr))
                self._leader = addr
                return result
            except grpc.aio.AioRpcError as e:
                if e.code() not in _RETRYABLE:
                    raise
                last = e
                hint = dict(e.trailing_metadata() or ()).get(LEADER_KEY)
                if hint:
                    if hint not in self.addresses:
                        self.addresses.append(hint)
                    self._leader = str(hint)
                    continue  # follow the redirect immediately
                self._leader = None
                await asyncio.sleep(delay * (0.5 + random.random()))  # noqa: S311  # nosec B311
                delay = min(delay * 2, 1.0)
        assert last is not None
        raise last

    def _next(self) -> int:
        self.seq += 1
        return self.seq

    # -- public API ------------------------------------------------------------

    async def get(self, key: str) -> bytes | None:
        r = await self._call(lambda s: s.Get(pb.GetRequest(key=key), timeout=self.timeout))
        return r.value if r.found else None

    async def scan(
        self, prefix: str = "", start_after: str = "", limit: int = 100
    ) -> tuple[list[tuple[str, int]], bool]:
        """Return ([(key, value_size), ...], more) in key order."""
        req = pb.ScanRequest(prefix=prefix, start_after=start_after, limit=limit)
        r = await self._call(lambda s: s.Scan(req, timeout=self.timeout))
        return [(k.key, k.value_size) for k in r.keys], bool(r.more)

    async def put(self, key: str, value: bytes) -> bytes | None:
        async with self._write_lock:
            req = pb.PutRequest(client_id=self.client_id, sequence=self._next(), key=key, value=value)
            r = await self._call(lambda s: s.Put(req, timeout=self.timeout))
        return r.previous if r.had_previous else None

    async def delete(self, key: str) -> bool:
        async with self._write_lock:
            req = pb.DeleteRequest(client_id=self.client_id, sequence=self._next(), key=key)
            r = await self._call(lambda s: s.Delete(req, timeout=self.timeout))
        return bool(r.deleted)

    async def compare_and_swap(self, key: str, expected: bytes | None, new: bytes) -> bool:
        async with self._write_lock:
            req = pb.CompareAndSwapRequest(
                client_id=self.client_id,
                sequence=self._next(),
                key=key,
                expected_present=expected is not None,
                expected=expected or b"",
                new_value=new,
            )
            r = await self._call(lambda s: s.CompareAndSwap(req, timeout=self.timeout))
        return bool(r.swapped)

    async def isolate(self, addr: str, seconds: int) -> pb.IsolateResponse:
        """Chaos test: cut the node at `addr` off the network (needs an admin-* certificate)."""
        stub = pb_grpc.AdminStub(self._channel(addr))
        return await stub.Isolate(pb.IsolateRequest(seconds=seconds), timeout=self.timeout)

    async def status(self, addr: str) -> pb.StatusResponse:
        return await self._stub(addr).Status(pb.StatusRequest(), timeout=self.timeout)


# ---------------------------------------------------------------- CLI


def _read(path: str | None) -> bytes | None:
    if not path:
        return None
    with open(path, "rb") as f:
        return f.read()


async def _main(args: argparse.Namespace) -> int:
    client = KVClient(
        args.servers.split(","), ca=_read(args.ca), cert=_read(args.cert), key=_read(args.key_file)
    )
    async with client:
        if args.cmd == "get":
            v = await client.get(args.key)
            if v is None:
                print("(not found)", file=sys.stderr)
                return 1
            sys.stdout.buffer.write(v + b"\n")
        elif args.cmd == "put":
            await client.put(args.key, args.value.encode())
            print("OK")
        elif args.cmd == "delete":
            print("deleted" if await client.delete(args.key) else "(not found)")
        elif args.cmd == "cas":
            exp = None if args.expected == "-" else args.expected.encode()
            ok = await client.compare_and_swap(args.key, exp, args.new.encode())
            print("swapped" if ok else "not swapped")
            return 0 if ok else 2
        elif args.cmd == "status":
            from google.protobuf.json_format import MessageToDict

            out = []
            for addr in client.addresses:
                try:
                    st = await client.status(addr)
                    out.append(MessageToDict(st, always_print_fields_with_no_presence=True))
                except grpc.aio.AioRpcError as e:
                    out.append({"address": addr, "error": e.code().name})
            print(json.dumps(out, indent=2))
    return 0


def cli() -> None:
    p = argparse.ArgumentParser(prog="kvraft-cli", description="KVRaft command-line client")
    p.add_argument("--servers", default="localhost:7001,localhost:7002,localhost:7003")
    p.add_argument("--ca", help="CA certificate (PEM); omit only for insecure dev clusters")
    p.add_argument("--cert", help="client certificate (PEM)")
    p.add_argument("--key", dest="key_file", help="client private key (PEM)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("get").add_argument("key")
    sp = sub.add_parser("put")
    sp.add_argument("key")
    sp.add_argument("value")
    sub.add_parser("delete").add_argument("key")
    sc = sub.add_parser("cas", help="compare-and-swap; use '-' as expected for 'key must be absent'")
    sc.add_argument("key")
    sc.add_argument("expected")
    sc.add_argument("new")
    sub.add_parser("status")
    args = p.parse_args()
    try:
        sys.exit(asyncio.run(_main(args)))
    except grpc.aio.AioRpcError as e:
        print(f"error: {e.code().name}: {e.details()}", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    cli()
