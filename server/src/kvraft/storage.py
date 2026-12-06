"""Durable storage for Raft state.

On-disk layout (one directory per node, created with mode 0700):

    meta.json        current term + vote, replaced atomically
    log-<epoch>.wal  append-only log records (see format below)
    snapshot.bin     latest state-machine snapshot, replaced atomically;
                     its header names the WAL epoch that goes with it

Taking a snapshot writes a *new* WAL file (next epoch) holding only the
entries after the snapshot, then atomically swaps in the snapshot that points
at it, then deletes the old WAL. A crash at any point leaves a consistent
(snapshot, WAL) pair on disk.

Each log record is framed as::

    u32 payload_length | u32 crc32(payload) | payload
    payload = u64 index | u64 term | command bytes

A crash in the middle of an append leaves a torn record at the tail; it is
detected by length/CRC check on startup and truncated away. That is safe
because Raft only acknowledges an entry after the write was fsync'ed, so a
torn record was never acknowledged to anyone. A bad CRC in the *middle* of
the log means real corruption and refuses to start.

Nothing here uses pickle or any other code-executing format.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

_HEADER = struct.Struct(">II")  # length, crc32
_ENTRY_HEAD = struct.Struct(">QQ")  # index, term
_SNAP_HEAD = struct.Struct(">QQQI")  # last index, last term, wal epoch, crc32(data)
_MAX_RECORD = 64 * 1024 * 1024


class CorruptStorageError(RuntimeError):
    """Raised when persisted data fails integrity checks."""


@dataclass(slots=True, frozen=True)
class Entry:
    term: int
    command: bytes


@dataclass(slots=True, frozen=True)
class Snapshot:
    last_index: int
    last_term: int
    data: bytes


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: Path, data: bytes, fsync: bool) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        if fsync:
            os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    if fsync:
        _fsync_dir(path.parent)


class Storage:
    """Abstract persistence API used by the Raft core."""

    def load(self) -> tuple[int, str | None, Snapshot | None, list[Entry]]:
        """Return (term, voted_for, snapshot, entries after the snapshot)."""
        raise NotImplementedError

    def save_meta(self, term: int, voted_for: str | None) -> None:
        raise NotImplementedError

    def append(self, first_index: int, entries: list[Entry]) -> None:
        raise NotImplementedError

    def truncate_from(self, index: int) -> None:
        """Delete entries with index >= `index`."""
        raise NotImplementedError

    def save_snapshot(self, snapshot: Snapshot, remaining_first: int, remaining: list[Entry]) -> None:
        """Persist a snapshot and rewrite the log to only `remaining` entries."""
        raise NotImplementedError

    def close(self) -> None:
        pass


class MemoryStorage(Storage):
    """Non-durable storage for tests; survives a simulated crash because the
    object is kept by the test harness and handed to the restarted node."""

    def __init__(self) -> None:
        self.term = 0
        self.voted_for: str | None = None
        self.snapshot: Snapshot | None = None
        self.first_index = 1
        self.entries: list[Entry] = []

    def load(self) -> tuple[int, str | None, Snapshot | None, list[Entry]]:
        return self.term, self.voted_for, self.snapshot, list(self.entries)

    def save_meta(self, term: int, voted_for: str | None) -> None:
        self.term, self.voted_for = term, voted_for

    def append(self, first_index: int, entries: list[Entry]) -> None:
        assert first_index == self.first_index + len(self.entries), "non-contiguous append"
        self.entries.extend(entries)

    def truncate_from(self, index: int) -> None:
        del self.entries[max(0, index - self.first_index) :]

    def save_snapshot(self, snapshot: Snapshot, remaining_first: int, remaining: list[Entry]) -> None:
        self.snapshot = snapshot
        self.first_index = remaining_first
        self.entries = list(remaining)


class StorageClosedError(RuntimeError):
    pass


class FileStorage(Storage):
    """Crash-safe file storage. Not thread-safe: the Raft core is single-threaded."""

    def __init__(self, directory: str | os.PathLike[str], fsync: bool = True) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fsync = fsync
        self._meta = self.dir / "meta.json"
        self._epoch = 0
        self._wal = self._wal_path(0)
        self._snap = self.dir / "snapshot.bin"
        self._offsets: list[int] = []  # byte offset of each record, by position
        self._first_index = 1
        self._fd: int | None = None
        self._closed = False

    def _check_open(self) -> None:
        if self._closed:
            raise StorageClosedError("storage is closed")

    def _wal_path(self, epoch: int) -> Path:
        return self.dir / f"log-{epoch}.wal"

    # -- loading -----------------------------------------------------------

    def load(self) -> tuple[int, str | None, Snapshot | None, list[Entry]]:
        term, voted_for = 0, None
        if self._meta.exists():
            meta = json.loads(self._meta.read_text())
            term = int(meta["term"])
            voted_for = meta.get("voted_for")
            if voted_for is not None and not isinstance(voted_for, str):
                raise CorruptStorageError("meta.json: voted_for must be a string")

        snapshot = self._load_snapshot()
        self._wal = self._wal_path(self._epoch)
        entries = self._load_wal(snapshot)
        for stale in self.dir.glob("log-*.wal"):
            if stale != self._wal:
                stale.unlink()  # leftover from a crash mid-snapshot
        self._fd = os.open(self._wal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        return term, voted_for, snapshot, entries

    def _load_snapshot(self) -> Snapshot | None:
        if not self._snap.exists():
            return None
        raw = self._snap.read_bytes()
        if len(raw) < _SNAP_HEAD.size:
            raise CorruptStorageError("snapshot.bin truncated")
        # (epoch is read here so load() can open the matching WAL)
        idx, term, self._epoch, crc = _SNAP_HEAD.unpack_from(raw)
        data = raw[_SNAP_HEAD.size :]
        if zlib.crc32(data) != crc:
            raise CorruptStorageError("snapshot.bin checksum mismatch")
        return Snapshot(idx, term, data)

    def _load_wal(self, snapshot: Snapshot | None) -> list[Entry]:
        entries: list[Entry] = []
        self._offsets = []
        snap_index = snapshot.last_index if snapshot else 0
        self._first_index = snap_index + 1
        if not self._wal.exists():
            return entries
        raw = self._wal.read_bytes()
        pos, expected = 0, None
        while pos < len(raw):
            if pos + _HEADER.size > len(raw):
                break  # torn header
            length, crc = _HEADER.unpack_from(raw, pos)
            body_start = pos + _HEADER.size
            body = raw[body_start : body_start + length]
            if length > _MAX_RECORD or len(body) < length:
                break  # torn body
            if zlib.crc32(body) != crc:
                if body_start + length == len(raw):
                    break  # torn final record
                raise CorruptStorageError(f"WAL: checksum mismatch at byte {pos}")
            index, term = _ENTRY_HEAD.unpack_from(body)
            if expected is not None and index != expected:
                raise CorruptStorageError(f"WAL: expected index {expected}, found {index}")
            expected = index + 1
            if index > snap_index:
                if not entries:
                    if index != snap_index + 1:
                        raise CorruptStorageError("WAL: gap after snapshot")
                self._offsets.append(pos)
                entries.append(Entry(term, bytes(body[_ENTRY_HEAD.size :])))
            pos = body_start + length
        if pos < len(raw):
            log.warning("discarding torn tail of WAL (%d bytes)", len(raw) - pos)
            os.truncate(self._wal, pos)
        # Records at or below the snapshot may remain until the next rewrite.
        # Keep their bytes in place: offsets list only tracks live entries.
        return entries

    # -- writes ------------------------------------------------------------

    def save_meta(self, term: int, voted_for: str | None) -> None:
        self._check_open()
        payload = json.dumps({"term": term, "voted_for": voted_for}).encode()
        _atomic_write(self._meta, payload, self.fsync)

    def append(self, first_index: int, entries: list[Entry]) -> None:
        self._check_open()
        if not entries:
            return
        if first_index != self._first_index + len(self._offsets):
            raise AssertionError("non-contiguous append")
        assert self._fd is not None, "load() must be called first"
        end = os.lseek(self._fd, 0, os.SEEK_END)
        chunks = []
        for i, e in enumerate(entries):
            body = _ENTRY_HEAD.pack(first_index + i, e.term) + e.command
            self._offsets.append(end)
            rec = _HEADER.pack(len(body), zlib.crc32(body)) + body
            chunks.append(rec)
            end += len(rec)
        os.write(self._fd, b"".join(chunks))
        if self.fsync:
            os.fsync(self._fd)

    def truncate_from(self, index: int) -> None:
        self._check_open()
        pos = index - self._first_index
        if pos < 0:
            raise AssertionError("cannot truncate into the snapshot")
        if pos >= len(self._offsets):
            return
        os.truncate(self._wal, self._offsets[pos])
        del self._offsets[pos:]
        if self.fsync and self._fd is not None:
            os.fsync(self._fd)

    def save_snapshot(self, snapshot: Snapshot, remaining_first: int, remaining: list[Entry]) -> None:
        self._check_open()
        records, offsets, off = [], [], 0
        for i, e in enumerate(remaining):
            body = _ENTRY_HEAD.pack(remaining_first + i, e.term) + e.command
            rec = _HEADER.pack(len(body), zlib.crc32(body)) + body
            records.append(rec)
            offsets.append(off)
            off += len(rec)
        # 1. new WAL for the next epoch (not referenced by anything yet)
        new_epoch = self._epoch + 1
        new_wal = self._wal_path(new_epoch)
        _atomic_write(new_wal, b"".join(records), self.fsync)
        # 2. commit point: the snapshot now references the new WAL
        head = _SNAP_HEAD.pack(snapshot.last_index, snapshot.last_term, new_epoch, zlib.crc32(snapshot.data))
        _atomic_write(self._snap, head + snapshot.data, self.fsync)
        # 3. drop the old WAL
        if self._fd is not None:
            os.close(self._fd)
        old = self._wal
        self._epoch, self._wal = new_epoch, new_wal
        self._fd = os.open(self._wal, os.O_WRONLY | os.O_APPEND, 0o600)
        old.unlink(missing_ok=True)
        self._offsets = offsets
        self._first_index = remaining_first

    def close(self) -> None:
        self._closed = True
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
