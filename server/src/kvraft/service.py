"""Client-facing KV operations on top of a RaftNode, independent of gRPC.

Validation lives here so every transport (gRPC today, anything else later)
enforces the same limits.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from kvraft.raft import RaftNode
from kvraft.v1 import kvraft_pb2 as pb


class ValidationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Limits:
    max_key_bytes: int = 1024
    max_value_bytes: int = 1024 * 1024
    max_client_id_bytes: int = 128
    request_timeout: float = 5.0


class KVService:
    def __init__(self, node: RaftNode, limits: Limits | None = None) -> None:
        self.node = node
        self.limits = limits or Limits()

    # -- validation ----------------------------------------------------------

    def _check_key(self, key: str) -> None:
        n = len(key.encode())
        if n == 0:
            raise ValidationError("key must not be empty")
        if n > self.limits.max_key_bytes:
            raise ValidationError(f"key exceeds {self.limits.max_key_bytes} bytes")

    def _check_value(self, value: bytes) -> None:
        if len(value) > self.limits.max_value_bytes:
            raise ValidationError(f"value exceeds {self.limits.max_value_bytes} bytes")

    def _check_session(self, client_id: str, sequence: int) -> None:
        n = len(client_id.encode())
        if n == 0 or n > self.limits.max_client_id_bytes:
            raise ValidationError(f"client_id must be 1..{self.limits.max_client_id_bytes} bytes")
        if sequence == 0:
            raise ValidationError("sequence must start at 1")

    async def _propose(self, cmd: pb.Command) -> pb.CommandResult:
        result = await asyncio.wait_for(
            self.node.propose(cmd.SerializeToString()), self.limits.request_timeout
        )
        assert result is not None
        return result

    # -- operations ----------------------------------------------------------

    async def get(self, req: pb.GetRequest) -> pb.GetResponse:
        self._check_key(req.key)
        await asyncio.wait_for(self.node.read_barrier(), self.limits.request_timeout)
        value = self.node.sm.get(req.key)
        if value is None:
            return pb.GetResponse(found=False)
        return pb.GetResponse(found=True, value=value)

    async def scan(self, req: pb.ScanRequest) -> pb.ScanResponse:
        limit = req.limit or 100
        if not 1 <= limit <= 1000:
            raise ValidationError("limit must be between 1 and 1000")
        if len(req.prefix.encode()) > self.limits.max_key_bytes:
            raise ValidationError("prefix too long")
        await asyncio.wait_for(self.node.read_barrier(), self.limits.request_timeout)
        data = self.node.sm.data
        # O(n log n) per call: fine for an in-memory store of modest size.
        # A sorted container would make this O(log n + limit).
        keys = sorted(k for k in data if k.startswith(req.prefix) and k > req.start_after)
        page = keys[:limit]
        return pb.ScanResponse(
            keys=[pb.KeyInfo(key=k, value_size=len(data[k])) for k in page],
            more=len(keys) > limit,
        )

    async def put(self, req: pb.PutRequest) -> pb.PutResponse:
        self._check_session(req.client_id, req.sequence)
        self._check_key(req.key)
        self._check_value(req.value)
        cmd = pb.Command(
            client_id=req.client_id, sequence=req.sequence, put=pb.PutOp(key=req.key, value=req.value)
        )
        r = await self._propose(cmd)
        return pb.PutResponse(had_previous=r.had_previous, previous=r.previous)

    async def delete(self, req: pb.DeleteRequest) -> pb.DeleteResponse:
        self._check_session(req.client_id, req.sequence)
        self._check_key(req.key)
        cmd = pb.Command(client_id=req.client_id, sequence=req.sequence, delete=pb.DeleteOp(key=req.key))
        r = await self._propose(cmd)
        return pb.DeleteResponse(deleted=r.ok)

    async def compare_and_swap(self, req: pb.CompareAndSwapRequest) -> pb.CompareAndSwapResponse:
        self._check_session(req.client_id, req.sequence)
        self._check_key(req.key)
        self._check_value(req.expected)
        self._check_value(req.new_value)
        cmd = pb.Command(
            client_id=req.client_id,
            sequence=req.sequence,
            cas=pb.CompareAndSwapOp(
                key=req.key,
                expected_present=req.expected_present,
                expected=req.expected,
                new_value=req.new_value,
            ),
        )
        r = await self._propose(cmd)
        return pb.CompareAndSwapResponse(swapped=r.ok, had_previous=r.had_previous, previous=r.previous)
