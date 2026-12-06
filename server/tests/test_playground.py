"""The browser playground drives the real Raft code; make sure its API works
(it runs here under CPython; in the browser the same code runs on Pyodide)."""

from __future__ import annotations

import asyncio
import json

from kvraft.playground import Playground


async def _wait_leader(pg: Playground, timeout: float = 12.0) -> dict:  # type: ignore[type-arg]
    for _ in range(int(timeout / 0.2)):
        s = json.loads(await pg.state())
        if s["leader"]:
            return s
        await asyncio.sleep(0.2)
    raise AssertionError("no leader")


async def test_playground_story() -> None:
    pg = Playground(5, seed=7)
    await pg.start()
    try:
        s = await _wait_leader(pg)
        assert s["messages"], "the UI needs RPCs to animate"
        assert json.loads(await pg.put("color", "blue"))["ok"]
        assert json.loads(await pg.get("color"))["value"] == "blue"

        await pg.crash(s["leader"])
        s2 = await _wait_leader(pg)
        assert s2["leader"] != s["leader"]

        await pg.split()
        assert json.loads(await pg.put("color", "green"))["ok"], "majority side keeps working"
        await pg.heal()
        await pg.restart(s["leader"])
        await asyncio.sleep(4)
        final = json.loads(await pg.state())
        lasts = {n["lastIndex"] for n in final["nodes"]}
        assert len(lasts) == 1, f"logs should converge after healing: {lasts}"
        kinds = {e["kind"] for e in final["events"]}
        assert {"crash", "leader", "partition", "heal", "write"} <= kinds
    finally:
        await pg.stop()
