"""Mutation tests: deliberately break the consensus code and check that the
test suite notices. A test suite that still passes against a broken Raft
proves nothing.

Opt-in (they take a while and are timing-dependent):  pytest -m mutation
"""

from __future__ import annotations

import pytest

from kvraft import raft as raft_mod

from . import test_linearizability, test_raft

pytestmark = pytest.mark.mutation


async def _no_read_index(self: raft_mod.RaftNode) -> None:
    """Mutant: serve reads from any node that *thinks* it leads."""
    if self.role is not raft_mod.Role.LEADER:
        raise raft_mod.NotLeaderError(None)


def _commit_without_quorum(self: raft_mod.RaftNode) -> None:
    """Mutant: commit entries as soon as the leader has them."""
    if self.last_index > self.commit_index:
        self.commit_index = self.last_index
        self._apply_event.set()


async def test_detects_missing_read_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(raft_mod.RaftNode, "read_barrier", _no_read_index)
    with pytest.raises(BaseException):  # noqa: B017 - any failure means the mutant was caught
        await test_raft.test_minority_leader_cannot_serve_stale_reads()


@pytest.mark.parametrize("seed", [101, 202, 303])
async def test_detects_commit_without_quorum(monkeypatch: pytest.MonkeyPatch, seed: int) -> None:
    monkeypatch.setattr(raft_mod.RaftNode, "_advance_commit", _commit_without_quorum)
    with pytest.raises(BaseException):  # noqa: B017
        await test_linearizability.test_history_is_linearizable_under_chaos(seed)
