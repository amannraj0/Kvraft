"""A small linearizability checker for single-key register histories.

Implements the Wing & Gong search with memoization of (linearized-set, state),
the same idea used by Porcupine (Anish Athalye) and Knossos/Jepsen. Keys are
independent (P-compositionality), so each key's history is checked alone.

An operation whose outcome is unknown (the client gave up) is recorded with
ret = +inf and output = None: it may take effect at any point after its call,
or effectively never (linearized at the very end).
"""

from __future__ import annotations

import math
import sys
from collections import defaultdict
from dataclasses import dataclass

Value = bytes | None


@dataclass(frozen=True)
class Op:
    key: str
    kind: str  # "put" | "get" | "cas"
    arg: tuple[object, ...]  # put: (value,)  cas: (expected, new)
    output: object  # put: previous value; get: value; cas: swapped; None if unknown
    call: float
    ret: float  # math.inf if outcome unknown
    known: bool = True


def _step(state: Value, op: Op) -> tuple[bool, Value]:
    if op.kind == "put":
        (value,) = op.arg
        return (not op.known or op.output == state), value  # type: ignore[return-value]
    if op.kind == "get":
        return op.output == state, state
    if op.kind == "cas":
        expected, new = op.arg
        matches = state == expected
        if op.known and op.output != matches:
            return False, state
        return True, (new if matches else state)  # type: ignore[return-value]
    raise ValueError(op.kind)


def check_key(ops: list[Op], initial: Value = None) -> bool:
    ops = [o for o in ops if o.known or o.kind != "get"]  # unknown reads say nothing
    ops.sort(key=lambda o: o.call)
    n = len(ops)
    full = (1 << n) - 1
    seen: set[tuple[int, Value]] = set()
    sys.setrecursionlimit(max(10_000, 4 * n))

    def search(done: int, state: Value) -> bool:
        if done == full:
            return True
        if (done, state) in seen:
            return False
        seen.add((done, state))
        pending = [i for i in range(n) if not done >> i & 1]
        min_ret = min(ops[i].ret for i in pending)
        for i in pending:
            if ops[i].call > min_ret:
                break  # sorted by call: no later op can go first either
            ok, nxt = _step(state, ops[i])
            if ok and search(done | 1 << i, nxt):
                return True
        return False

    return search(0, initial)


def check_history(ops: list[Op]) -> list[str]:
    """Return the keys whose histories are NOT linearizable."""
    by_key: dict[str, list[Op]] = defaultdict(list)
    for o in ops:
        by_key[o.key].append(o)
    return [k for k, h in by_key.items() if not check_key(h)]


INF = math.inf
