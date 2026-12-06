"""The replicated key-value state machine.

Every replica applies the same commands in the same order, so everything here
must be deterministic: no clocks, no randomness, no iteration over unordered
sets that could differ between processes.
"""

from __future__ import annotations

from kvraft.v1 import kvraft_pb2 as pb


class KVStateMachine:
    def __init__(self, max_sessions: int = 10_000) -> None:
        self.data: dict[str, bytes] = {}
        self.sessions: dict[str, pb.ClientSession] = {}
        self.max_sessions = max_sessions

    # -- apply -------------------------------------------------------------

    def apply(self, index: int, raw: bytes) -> pb.CommandResult | None:
        """Apply the log entry at `index`. Empty bytes = leader no-op."""
        if not raw:
            return None
        cmd = pb.Command.FromString(raw)

        session = self.sessions.get(cmd.client_id) if cmd.client_id else None
        if session is not None and cmd.sequence <= session.last_sequence:
            # Duplicate (client retried after a timeout): never re-execute.
            # Only the latest result is cached; older sequences were already
            # answered, so the client is no longer waiting for them.
            return session.last_result

        result = self._execute(cmd)

        if cmd.client_id:
            s = pb.ClientSession(last_sequence=cmd.sequence, last_index=index)
            s.last_result.CopyFrom(result)
            self.sessions[cmd.client_id] = s
            if len(self.sessions) > self.max_sessions:
                self._evict_oldest_session()
        return result

    def _execute(self, cmd: pb.Command) -> pb.CommandResult:
        which = cmd.WhichOneof("op")
        if which == "put":
            key = cmd.put.key
            prev = self.data.get(key)
            self.data[key] = cmd.put.value
            return _result(True, prev)
        if which == "delete":
            key = cmd.delete.key
            prev = self.data.pop(key, None)
            return _result(prev is not None, prev)
        if which == "cas":
            op = cmd.cas
            prev = self.data.get(op.key)
            if op.expected_present:
                match = prev is not None and prev == op.expected
            else:
                match = prev is None
            if match:
                self.data[op.key] = op.new_value
            return _result(match, prev)
        # Unknown op from a newer version: fail deterministically on every node.
        return pb.CommandResult(ok=False)

    def _evict_oldest_session(self) -> None:
        # Deterministic: every replica has identical sessions, so the minimum
        # (last_index, client_id) is the same everywhere.
        victim = min(self.sessions, key=lambda c: (self.sessions[c].last_index, c))
        del self.sessions[victim]

    # -- reads -------------------------------------------------------------

    def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    # -- snapshots -----------------------------------------------------------

    def snapshot(self) -> bytes:
        snap = pb.KVSnapshot()
        for k, v in self.data.items():
            snap.data[k] = v
        for c, s in self.sessions.items():
            snap.sessions[c].CopyFrom(s)
        return bytes(snap.SerializeToString(deterministic=True))

    def restore(self, raw: bytes) -> None:
        snap = pb.KVSnapshot.FromString(raw)
        self.data = dict(snap.data)
        self.sessions = {}
        for c, s in snap.sessions.items():
            copy = pb.ClientSession()
            copy.CopyFrom(s)
            self.sessions[c] = copy


def _result(ok: bool, prev: bytes | None) -> pb.CommandResult:
    if prev is None:
        return pb.CommandResult(ok=ok)
    return pb.CommandResult(ok=ok, had_previous=True, previous=prev)
