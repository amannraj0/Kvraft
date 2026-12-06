"""Raft behaviour tests on a simulated cluster (elections, replication,
failures, persistence, snapshots)."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

from kvraft.raft import NotLeaderError, RaftConfig, Role
from kvraft.service import KVService, Limits
from kvraft.v1 import kvraft_pb2 as pb

from .sim import FAST, Cluster, SimClient


async def test_elects_single_stable_leader() -> None:
    c = Cluster(3, seed=1)
    await c.start()
    try:
        leader = await c.wait_leader()
        term = leader.current_term
        await asyncio.sleep(1.0)  # no failures -> no further elections
        c.check_one_leader_per_term()
        assert leader.role is Role.LEADER and leader.current_term == term
        assert all(n.leader_id == leader.id for n in c.up())
    finally:
        await c.shutdown()


async def test_reelection_after_leader_partitioned() -> None:
    c = Cluster(3, seed=2)
    await c.start()
    try:
        old = await c.wait_leader()
        others = [i for i in c.ids if i != old.id]
        c.net.partition([old.id], others)
        new = await c.wait_leader(among=others)
        assert new.current_term > old.current_term
        await asyncio.sleep(FAST.election_timeout_max * 2)
        assert old.role is not Role.LEADER, "check-quorum should make the isolated leader step down"
        c.net.heal()
        await asyncio.sleep(0.5)
        c.check_one_leader_per_term()
        assert old.current_term >= new.current_term
    finally:
        await c.shutdown()


async def test_no_leader_without_majority() -> None:
    c = Cluster(5, seed=3)
    await c.start()
    try:
        await c.wait_leader()
        for nid in c.ids[:3]:
            await c.crash(nid)
        await asyncio.sleep(1.5)
        assert not c.leaders()
    finally:
        await c.shutdown()


async def test_prevote_stops_rejoining_node_from_disrupting() -> None:
    c = Cluster(3, seed=4)
    await c.start()
    try:
        leader = await c.wait_leader()
        term = leader.current_term
        follower = next(i for i in c.ids if i != leader.id)
        c.net.partition([follower], [i for i in c.ids if i != follower])
        await asyncio.sleep(1.5)  # the isolated node times out many times
        assert c.node(follower).current_term == term, "pre-vote must not bump the term"
        c.net.heal()
        await asyncio.sleep(0.5)
        assert leader.role is Role.LEADER and leader.current_term == term
    finally:
        await c.shutdown()


async def test_replicates_writes_to_all_nodes() -> None:
    c = Cluster(3, seed=5)
    await c.start()
    try:
        await c.wait_leader()
        cl = SimClient(c)
        await asyncio.gather(*(cl_put(c, f"k{i}", i) for i in range(50)))
        assert await cl.get("k7") == b"7"
        await c.wait_converged()
        datas = [n.sm.data for n in c.up()]
        assert all(d == datas[0] for d in datas) and len(datas[0]) == 50
        c.check_logs_agree()
    finally:
        await c.shutdown()


async def cl_put(c: Cluster, key: str, i: int) -> None:
    await SimClient(c).put(key, str(i).encode())


async def test_duplicate_request_applied_once() -> None:
    c = Cluster(3, seed=6)
    await c.start()
    try:
        leader = await c.wait_leader()
        svc = KVService(leader)
        req = pb.PutRequest(client_id="c1", sequence=1, key="x", value=b"first")
        await svc.put(req)
        retry = pb.PutRequest(client_id="c1", sequence=1, key="x", value=b"changed")  # same seq
        await svc.put(retry)
        assert leader.sm.get("x") == b"first"
        await svc.put(pb.PutRequest(client_id="c1", sequence=2, key="x", value=b"second"))
        assert leader.sm.get("x") == b"second"
    finally:
        await c.shutdown()


async def test_lagging_follower_catches_up() -> None:
    c = Cluster(3, seed=7)
    await c.start()
    try:
        leader = await c.wait_leader()
        lagger = next(i for i in c.ids if i != leader.id)
        c.net.partition([lagger], [i for i in c.ids if i != lagger])
        cl = SimClient(c)
        for i in range(100):
            await cl.put(f"k{i % 10}", str(i).encode())
        c.net.heal()
        await c.wait_converged()
        assert c.node(lagger).sm.data == leader.sm.data
    finally:
        await c.shutdown()


async def test_minority_leader_cannot_serve_stale_reads() -> None:
    c = Cluster(5, seed=8)
    await c.start()
    try:
        old = await c.wait_leader()
        await SimClient(c).put("k", b"v1")
        majority = [i for i in c.ids if i != old.id][:3]
        minority = [old.id] + [i for i in c.ids if i not in majority and i != old.id]
        c.net.partition(minority, majority)
        await c.wait_leader(among=majority)
        await SimClient(c).put("k", b"v2")  # SimClient finds the new leader
        # The deposed leader may not yet know it was deposed - ReadIndex must
        # still refuse to answer rather than return the stale "v1".
        svc = KVService(old, Limits(request_timeout=0.5))
        with pytest.raises((NotLeaderError, TimeoutError)):
            await svc.get(pb.GetRequest(key="k"))
    finally:
        await c.shutdown()


async def test_survives_crash_of_every_node(tmp_path) -> None:  # type: ignore[no-untyped-def]
    c = Cluster(3, seed=9, data_dir=str(tmp_path))
    await c.start()
    try:
        await c.wait_leader()
        cl = SimClient(c)
        for i in range(30):
            await cl.put(f"k{i}", b"v%d" % i)
        for nid in c.ids:
            await c.crash(nid)
        for nid in c.ids:
            await c.start_node(nid)
        await c.wait_leader()
        assert await SimClient(c).get("k29") == b"v29"
        await SimClient(c).put("after", b"restart")
        await c.wait_converged()
        c.check_logs_agree()
    finally:
        await c.shutdown()


async def test_snapshot_compacts_log_and_is_installed_on_lagger(tmp_path) -> None:  # type: ignore[no-untyped-def]
    cfg = dataclasses.replace(FAST, snapshot_threshold=20)
    c = Cluster(3, seed=10, config=cfg, data_dir=str(tmp_path))
    await c.start()
    try:
        leader = await c.wait_leader()
        lagger = next(i for i in c.ids if i != leader.id)
        c.net.partition([lagger], [i for i in c.ids if i != lagger])
        cl = SimClient(c)
        for i in range(120):
            await cl.put(f"k{i % 15}", str(i).encode())
        leader = await c.wait_leader(among=[i for i in c.ids if i != lagger])
        assert leader.snap_index > 0 and len(leader.entries) < 60
        c.net.heal()
        await c.wait_converged()
        assert c.node(lagger).counters.snapshots_installed >= 1
        assert c.node(lagger).sm.data == leader.sm.data
        # restart the lagger: it must come back from its snapshot + WAL
        await c.restart(lagger)
        await c.wait_converged()
        assert c.node(lagger).sm.data == leader.sm.data
    finally:
        await c.shutdown()


async def test_logs_converge_after_random_failures() -> None:
    """Many leader changes with uncommitted entries left behind (the paper's
    figure 7/8 situations): conflicting suffixes must be repaired and the
    committed prefix must never change."""
    c = Cluster(5, seed=11)
    await c.start()
    rng = c.rng
    try:
        for round_ in range(12):
            leader = await c.wait_leader(timeout=8)
            # leader accepts entries it cannot commit, then gets cut off
            for j in range(5):
                leader._append_local(_cmd(f"orphan-{round_}-{j}", leader.current_term))
            victims = rng.sample(c.ids, 2)
            c.net.partition([leader.id], [i for i in c.ids if i != leader.id])
            await asyncio.sleep(0.4)
            c.net.heal()
            for v in victims:
                if rng.random() < 0.5:
                    await c.restart(v)
            c.check_logs_agree()
        await SimClient(c).put("final", b"ok")
        await c.wait_converged(timeout=8)
        c.check_logs_agree()
        logs = [[n._entry(i) for i in range(n.snap_index + 1, n.last_index + 1)] for n in c.up()]
        assert all(lg == logs[0] for lg in logs)
    finally:
        await c.shutdown()


def _cmd(key: str, term: int):  # type: ignore[no-untyped-def]
    from kvraft.storage import Entry

    return Entry(
        term,
        pb.Command(client_id="orphan", sequence=1, put=pb.PutOp(key=key, value=b"x")).SerializeToString(),
    )


def test_config_validation() -> None:
    with pytest.raises(ValueError):
        RaftConfig(heartbeat_interval=1.0, election_timeout_min=0.5).validate()
    with pytest.raises(ValueError):
        RaftConfig(election_timeout_min=0.6, election_timeout_max=0.3).validate()
