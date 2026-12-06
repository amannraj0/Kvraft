#!/usr/bin/env python3
"""Closed-loop benchmark using the Python client (the Go `kvbench` tool is
the faster load generator; this one needs nothing but Python).

    PYTHONPATH=server/src python3 scripts/bench.py --workers 32 --duration 15 --read-ratio 0.9
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time
from pathlib import Path

from kvraft.client import KVClient


async def worker(client: KVClient, stop: float, read_ratio: float, keys: int, value: bytes,
                 lat_r: list[float], lat_w: list[float], errors: list[int]) -> None:
    while time.monotonic() < stop:
        key = f"bench-{random.randrange(keys)}"  # noqa: S311
        t0 = time.perf_counter()
        try:
            if random.random() < read_ratio:  # noqa: S311
                await client.get(key)
                lat_r.append(time.perf_counter() - t0)
            else:
                await client.put(key, value)
                lat_w.append(time.perf_counter() - t0)
        except Exception:  # noqa: BLE001
            errors[0] += 1


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] * 1000


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--servers", default="127.0.0.1:7001,127.0.0.1:7002,127.0.0.1:7003")
    ap.add_argument("--certs", default="deploy/certs")
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument("--duration", type=float, default=15)
    ap.add_argument("--read-ratio", type=float, default=0.9)
    ap.add_argument("--keys", type=int, default=1000)
    ap.add_argument("--value-size", type=int, default=128)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    d = Path(a.certs)
    creds = {"ca": (d / "ca.pem").read_bytes(), "cert": (d / "client-admin.pem").read_bytes(),
             "key": (d / "client-admin.key").read_bytes()}
    clients = [KVClient(a.servers.split(","), **creds) for _ in range(a.workers)]
    value = b"x" * a.value_size
    for c in clients[:1]:
        await c.put("warmup", b"1")
    lat_r: list[float] = []
    lat_w: list[float] = []
    errors = [0]
    start = time.monotonic()
    stop = start + a.duration
    await asyncio.gather(*(worker(c, stop, a.read_ratio, a.keys, value, lat_r, lat_w, errors)
                           for c in clients))
    elapsed = time.monotonic() - start
    for c in clients:
        await c.close()
    ops = len(lat_r) + len(lat_w)
    res = {
        "workers": a.workers, "read_ratio": a.read_ratio, "seconds": round(elapsed, 1),
        "ops": ops, "errors": errors[0], "ops_per_sec": round(ops / elapsed),
        "read_p50_ms": round(pct(lat_r, 0.5), 2), "read_p99_ms": round(pct(lat_r, 0.99), 2),
        "write_p50_ms": round(pct(lat_w, 0.5), 2), "write_p99_ms": round(pct(lat_w, 0.99), 2),
        "mean_ms": round(statistics.fmean(lat_r + lat_w) * 1000, 2) if ops else 0,
    }
    print(json.dumps(res) if a.json else "\n".join(f"{k:>14}: {v}" for k, v in res.items()))


if __name__ == "__main__":
    asyncio.run(main())
