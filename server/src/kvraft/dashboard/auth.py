"""Dashboard authentication: scrypt password hashes, server-side sessions,
CSRF tokens and login throttling.

Nothing secret ever goes to the browser except an opaque, random session id
in an HttpOnly cookie that scripts cannot read.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1
_MAXMEM = 64 * 1024 * 1024


def hash_password(password: str) -> str:
    """Return 'scrypt:N:r:p:salt:hash' (base64 parts) for storing in an env var.
    ':' is used as separator because '$' gets mangled by shells and Compose."""
    if len(password) < 12:
        raise ValueError("password must be at least 12 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, maxmem=_MAXMEM, dklen=32
    )
    b64 = base64.b64encode
    return f"scrypt:{_SCRYPT_N}:{_SCRYPT_R}:{_SCRYPT_P}:{b64(salt).decode()}:{b64(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.strip().split(":")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(hash_b64)
        digest = hashlib.scrypt(
            password.encode()[:1024],
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=_MAXMEM,
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


@dataclass(slots=True)
class Session:
    sid: str
    csrf: str
    created: float
    last_seen: float
    role: str = "admin"  # "admin" (password) or "guest" (public demo)


@dataclass
class SessionStore:
    idle_timeout: float = 30 * 60
    absolute_timeout: float = 12 * 3600
    max_sessions: int = 200
    _sessions: dict[str, Session] = field(default_factory=dict)

    def create(self, role: str = "admin") -> Session:
        self._purge()
        if len(self._sessions) >= self.max_sessions:
            oldest = min(self._sessions.values(), key=lambda s: s.last_seen)
            del self._sessions[oldest.sid]
        now = time.monotonic()
        s = Session(secrets.token_urlsafe(32), secrets.token_urlsafe(32), now, now, role)
        self._sessions[s.sid] = s
        return s

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        s = self._sessions.get(sid)
        if s is None:
            return None
        now = time.monotonic()
        if now - s.last_seen > self.idle_timeout or now - s.created > self.absolute_timeout:
            del self._sessions[sid]
            return None
        s.last_seen = now
        return s

    def delete(self, sid: str | None) -> None:
        if sid:
            self._sessions.pop(sid, None)

    def _purge(self) -> None:
        now = time.monotonic()
        dead = [
            k
            for k, s in self._sessions.items()
            if now - s.last_seen > self.idle_timeout or now - s.created > self.absolute_timeout
        ]
        for k in dead:
            del self._sessions[k]


@dataclass
class LoginThrottle:
    """Limits failed logins per client address and globally (credential stuffing)."""

    per_client: int = 5
    global_limit: int = 50
    window: float = 15 * 60
    _by_client: dict[str, deque[float]] = field(default_factory=dict)
    _global: deque[float] = field(default_factory=deque)

    def _trim(self, q: deque[float], now: float) -> None:
        while q and now - q[0] > self.window:
            q.popleft()

    def blocked(self, client: str) -> bool:
        now = time.monotonic()
        q = self._by_client.get(client, deque())
        self._trim(q, now)
        self._trim(self._global, now)
        return len(q) >= self.per_client or len(self._global) >= self.global_limit

    def failure(self, client: str) -> None:
        now = time.monotonic()
        if len(self._by_client) > 10_000:
            self._by_client.clear()
        self._by_client.setdefault(client, deque()).append(now)
        self._global.append(now)

    def success(self, client: str) -> None:
        self._by_client.pop(client, None)
