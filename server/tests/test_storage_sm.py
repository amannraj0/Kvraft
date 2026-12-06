from __future__ import annotations

import os
import stat

import pytest

from kvraft.state_machine import KVStateMachine
from kvraft.storage import CorruptStorageError, Entry, FileStorage, Snapshot
from kvraft.v1 import kvraft_pb2 as pb

# ------------------------------------------------------------------ storage


def _fresh(tmp_path) -> FileStorage:  # type: ignore[no-untyped-def]
    s = FileStorage(tmp_path / "n1")
    s.load()
    return s


def test_roundtrip_meta_and_entries(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.save_meta(7, "node-2")
    s.append(1, [Entry(1, b"a"), Entry(1, b"b"), Entry(2, b"c")])
    s.truncate_from(3)
    s.append(3, [Entry(3, b"d")])
    s.close()
    term, vote, snap, entries = FileStorage(tmp_path / "n1").load()
    assert (term, vote, snap) == (7, "node-2", None)
    assert entries == [Entry(1, b"a"), Entry(1, b"b"), Entry(3, b"d")]


def test_files_are_private(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.save_meta(1, None)
    s.append(1, [Entry(1, b"secret")])
    assert stat.S_IMODE(os.stat(tmp_path / "n1").st_mode) == 0o700
    for f in (tmp_path / "n1").iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, f


def test_torn_tail_is_discarded(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.append(1, [Entry(1, b"a"), Entry(1, b"b")])
    s.close()
    wal = tmp_path / "n1" / "log-0.wal"
    data = wal.read_bytes()
    wal.write_bytes(data[:-3])  # crash mid-write of the last record
    s2 = FileStorage(tmp_path / "n1")
    _, _, _, entries = s2.load()
    assert entries == [Entry(1, b"a")]
    s2.append(2, [Entry(2, b"c")])  # and appending afterwards works
    s2.close()
    assert FileStorage(tmp_path / "n1").load()[3] == [Entry(1, b"a"), Entry(2, b"c")]


def test_corruption_in_middle_is_detected(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.append(1, [Entry(1, b"aaaa"), Entry(1, b"bbbb")])
    s.close()
    wal = tmp_path / "n1" / "log-0.wal"
    data = bytearray(wal.read_bytes())
    data[20] ^= 0xFF  # flip a bit inside the first record
    wal.write_bytes(bytes(data))
    with pytest.raises(CorruptStorageError):
        FileStorage(tmp_path / "n1").load()


def test_snapshot_rewrites_wal_and_survives_restart(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.append(1, [Entry(1, bytes([i])) for i in range(10)])
    s.save_snapshot(Snapshot(6, 1, b"state@6"), 7, [Entry(1, bytes([i])) for i in range(6, 10)])
    s.append(11, [Entry(2, b"new")])
    s.close()
    files = sorted(p.name for p in (tmp_path / "n1").iterdir())
    assert files == ["log-1.wal", "snapshot.bin"]
    _, _, snap, entries = FileStorage(tmp_path / "n1").load()
    assert snap == Snapshot(6, 1, b"state@6")
    assert len(entries) == 5 and entries[-1] == Entry(2, b"new")


def test_crash_between_wal_rewrite_and_snapshot_swap(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.append(1, [Entry(1, b"a"), Entry(1, b"b")])
    s.close()
    # simulate: new-epoch WAL was written, but the snapshot swap never happened
    (tmp_path / "n1" / "log-1.wal").write_bytes(b"garbage from an interrupted snapshot")
    _, _, snap, entries = FileStorage(tmp_path / "n1").load()
    assert snap is None and entries == [Entry(1, b"a"), Entry(1, b"b")]
    assert not (tmp_path / "n1" / "log-1.wal").exists()


def test_corrupt_snapshot_detected(tmp_path) -> None:  # type: ignore[no-untyped-def]
    s = _fresh(tmp_path)
    s.save_snapshot(Snapshot(3, 1, b"x" * 100), 4, [])
    s.close()
    p = tmp_path / "n1" / "snapshot.bin"
    raw = bytearray(p.read_bytes())
    raw[-1] ^= 1
    p.write_bytes(bytes(raw))
    with pytest.raises(CorruptStorageError):
        FileStorage(tmp_path / "n1").load()


# ------------------------------------------------------------------ state machine


def _put(cid: str, seq: int, key: str, value: bytes) -> bytes:
    return pb.Command(client_id=cid, sequence=seq, put=pb.PutOp(key=key, value=value)).SerializeToString()


def test_put_delete_cas() -> None:
    sm = KVStateMachine()
    r = sm.apply(1, _put("c", 1, "k", b"v1"))
    assert r is not None and r.ok and not r.had_previous
    r = sm.apply(2, _put("c", 2, "k", b"v2"))
    assert r is not None and r.previous == b"v1"
    cas = pb.Command(
        client_id="c",
        sequence=3,
        cas=pb.CompareAndSwapOp(key="k", expected_present=True, expected=b"nope", new_value=b"x"),
    )
    r = sm.apply(3, cas.SerializeToString())
    assert r is not None and not r.ok and sm.get("k") == b"v2"
    cas = pb.Command(
        client_id="c", sequence=4, cas=pb.CompareAndSwapOp(key="new", expected_present=False, new_value=b"x")
    )
    r = sm.apply(4, cas.SerializeToString())
    assert r is not None and r.ok and sm.get("new") == b"x"
    d = pb.Command(client_id="c", sequence=5, delete=pb.DeleteOp(key="k"))
    r = sm.apply(5, d.SerializeToString())
    assert r is not None and r.ok and sm.get("k") is None


def test_duplicates_return_cached_result() -> None:
    sm = KVStateMachine()
    first = sm.apply(1, _put("c", 1, "k", b"a"))
    again = sm.apply(2, _put("c", 1, "k", b"b"))
    assert again == first and sm.get("k") == b"a"
    assert sm.apply(3, b"") is None  # leader no-op


def test_session_eviction_is_deterministic() -> None:
    a, b = KVStateMachine(max_sessions=3), KVStateMachine(max_sessions=3)
    for sm in (a, b):
        for i in range(10):
            sm.apply(i + 1, _put(f"client-{i}", 1, "k", b"v"))
    assert a.sessions.keys() == b.sessions.keys() == {"client-7", "client-8", "client-9"}


def test_snapshot_roundtrip() -> None:
    sm = KVStateMachine()
    for i in range(20):
        sm.apply(i + 1, _put(f"c{i % 3}", i + 1, f"k{i}", bytes([i])))
    raw = sm.snapshot()
    other = KVStateMachine()
    other.restore(raw)
    assert other.data == sm.data
    assert other.sessions == sm.sessions
    assert raw == other.snapshot(), "snapshot encoding must be deterministic"
