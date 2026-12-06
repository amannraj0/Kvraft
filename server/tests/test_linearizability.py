"""Jepsen-style test: concurrent clients + an unreliable network + random
partitions and crashes, then check the recorded history is linearizable."""

from __future__ import annotations

import asyncio
import dataclasses
import math
import time

import pytest

from .linearizability import Op, check_history, check_key
from .sim import FAST, Cluster, SimClient

KEYS = ["a", "b", "c"]


def test_checker_accepts_and_rejects() -> None:
    ok = [Op("k", "put", (b"1",), None, 0, 1), Op("k", "get", (), b"1", 2, 3)]
    assert check_key(ok)
    stale = [Op("k", "put", (b"1",), None, 0, 1), Op("k", "get", (), None, 2, 3)]
    assert not check_key(stale)
    concurrent = [
        Op("k", "put", (b"1",), None, 0, 5),
        Op("k", "get", (), None, 1, 2),
        Op("k", "get", (), b"1", 3, 4),
    ]
    assert check_key(concurrent)
    unknown = [Op("k", "put", (b"1",), None, 0, math.inf, known=False), Op("k", "get", (), b"1", 5, 6)]
    assert check_key(unknown)


async def _client_loop(c: Cluster, history: list[Op], stop: float, idx: int) -> None:
    cl = SimClient(c, timeout=0.3, sticky=False)
    rng = c.rng
    n = 0
    while time.monotonic() < stop:
        key = rng.choice(KEYS)
        r = rng.random()
        start = time.monotonic()
        try:
            if r < 0.4:
                v = f"{idx}-{n}".encode()
                resp = await cl.put(key, v)
                prev = resp.previous if resp.had_previous else None
                history.append(Op(key, "put", (v,), prev, start, time.monotonic()))
            elif r < 0.8:
                got = await cl.get(key)
                history.append(Op(key, "get", (), got, start, time.monotonic()))
            else:
                exp = rng.choice([None, f"{rng.randrange(5)}-{rng.randrange(5)}".encode()])
                new = f"{idx}-{n}".encode()
                swapped = await cl.cas(key, exp, new)
                history.append(Op(key, "cas", (exp, new), swapped, start, time.monotonic()))
        except TimeoutError:
            # Outcome unknown: may or may not have taken effect.
            if r < 0.4:
                history.append(Op(key, "put", (v,), None, start, math.inf, known=False))
            elif r >= 0.8:
                history.append(Op(key, "cas", (exp, new), None, start, math.inf, known=False))
        n += 1


async def _nemesis(c: Cluster, stop: float) -> None:
    rng = c.rng
    while time.monotonic() < stop - 1.0:
        await asyncio.sleep(rng.uniform(0.2, 0.6))
        action = rng.random()
        leaders = c.leaders()
        if action < 0.3 and leaders:
            # Isolate the leader: it keeps believing it leads for a while, which
            # is exactly when stale reads / lost writes would show up.
            lead = rng.choice(leaders).id
            c.net.partition([lead], [i for i in c.ids if i != lead])
        elif action < 0.5:
            ids = c.ids[:]
            rng.shuffle(ids)
            cut = rng.randint(1, 2)
            c.net.partition(ids[:cut], ids[cut:])
        elif action < 0.7:
            await c.restart(rng.choice(c.ids))
        else:
            c.net.heal()
    c.net.heal()


@pytest.mark.parametrize("seed", [101, 202, 303, 404, 505])
async def test_history_is_linearizable_under_chaos(seed: int) -> None:
    # A wide election-timeout spread means a deposed leader can keep believing
    # it leads (until check-quorum fires) while a new leader is already
    # accepting writes - the window in which stale reads would appear.
    cfg = dataclasses.replace(FAST, election_timeout_min=0.15, election_timeout_max=0.6)
    c = Cluster(5, seed=seed, config=cfg)
    c.net.drop_rate = 0.05
    c.net.max_delay = 0.01
    await c.start()
    history: list[Op] = []
    try:
        await c.wait_leader()
        stop = time.monotonic() + 4.0
        await asyncio.gather(_nemesis(c, stop), *(_client_loop(c, history, stop, i) for i in range(5)))
        c.net.drop_rate = 0.0
        await c.wait_converged(timeout=10)
        c.check_logs_agree()
    finally:
        await c.shutdown()
    known = sum(1 for o in history if o.known)
    assert known > 50, f"too few completed operations ({known}) to be meaningful"
    assert check_history(history) == []
