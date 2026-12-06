"""KVRaft dashboard: a backend-for-frontend (BFF).

The browser never talks to the cluster. This server holds the mTLS client
certificate, talks gRPC to the nodes and exposes a small JSON API to the
single-page app it serves. So the browser never receives:

* certificates, private keys or any credential except an opaque session id
  in an HttpOnly cookie that scripts cannot read
* node network addresses or internal error details
* source maps or unminified code (the frontend build disables them)

Protections: scrypt-hashed password, server-side sessions with idle and
absolute timeouts, login throttling, CSRF token + Origin check on every
state-changing request, strict Content-Security-Policy and other security
headers, request-size limits, and a read-only mode.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import mimetypes
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import grpc
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from kvraft.dashboard.auth import LoginThrottle, Session, SessionStore, verify_password
from kvraft.dashboard.loadtest import ClientFactory, LoadTest
from kvraft.dashboard.poller import ClusterPoller
from kvraft.v1 import kvraft_pb2 as pb

log = logging.getLogger(__name__)

COOKIE = "__Host-kvraft_session"
GUEST_PREFIX = "guest:"
GUEST_MAX_KEYS = 500
GUEST_MAX_VALUE = 1024
GUEST_LOAD = {"workers": 8, "duration": 15}
CHAOS_COOLDOWN = 20.0
RESET_INTERVAL = 30 * 60
MAX_BODY = 2 * 1024 * 1024

SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "font-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'; upgrade-insecure-requests"
    ),
    "strict-transport-security": "max-age=63072000; includeSubDomains",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


class KVBackend(Protocol):
    """The subset of KVClient the dashboard uses (lets tests use a fake)."""

    async def get(self, key: str) -> bytes | None: ...
    async def put(self, key: str, value: bytes) -> bytes | None: ...
    async def delete(self, key: str) -> bool: ...
    async def compare_and_swap(self, key: str, expected: bytes | None, new: bytes) -> bool: ...
    async def scan(
        self, prefix: str = "", start_after: str = "", limit: int = 100
    ) -> tuple[list[tuple[str, int]], bool]: ...
    async def status(self, addr: str) -> pb.StatusResponse: ...


@dataclass
class DashboardConfig:
    addresses: list[str]
    password_hash: str
    static_dir: Path | None
    read_only: bool = False
    secure_cookies: bool = True
    # Public demo: visitors can enter without a password as "guest". Guests
    # may only change keys under GUEST_PREFIX, with tight limits; guest and
    # load-test data is wiped every RESET_INTERVAL.
    guest: bool = False


class _ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status, self.message = status, message


# ---------------------------------------------------------------- middleware


class SecurityMiddleware:
    """Adds security headers to every response and caps request bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        length = headers.get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            await JSONResponse({"error": "Request body too large"}, status_code=413)(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > MAX_BODY:
                    raise _ApiError(413, "Request body too large")
            return msg

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"server"]
                for k, v in SECURITY_HEADERS.items():
                    raw.append((k.encode(), v.encode()))
                message["headers"] = raw
            await send(message)

        await self.app(scope, limited_receive, send_with_headers)


# ---------------------------------------------------------------- app factory


def create_app(
    cfg: DashboardConfig,
    kv: KVBackend,
    poll_interval: float = 1.0,
    make_client: ClientFactory | None = None,
    isolate: Callable[[str, int], Awaitable[object]] | None = None,
) -> Starlette:
    sessions = SessionStore()
    throttle = LoginThrottle()
    loadtest = LoadTest(None if cfg.read_only else make_client)
    poller = ClusterPoller(
        cfg.addresses,
        kv.status,
        interval=poll_interval,
        probe=lambda: kv.get("__dashboard_probe"),
        extra=loadtest.state,
    )
    loadtest.on_event = poller.add_event
    guest_throttle = LoginThrottle(per_client=30, global_limit=2000, window=3600)
    chaos = {"last": 0.0, "load_last": 0.0}

    def perms(s: Session) -> dict[str, object]:
        guest = s.role == "guest"
        return {
            "authenticated": True,
            "csrf": s.csrf,
            "role": s.role,
            "readOnly": cfg.read_only,
            "loadTest": loadtest.available,
            "isolate": isolate is not None and not cfg.read_only,
            "writePrefix": GUEST_PREFIX if guest else "",
            "limits": GUEST_LOAD if guest else {"workers": 32, "duration": 60},
        }

    def check_key_allowed(s: Session, key: str, value: str | None = None) -> None:
        if s.role != "guest":
            return
        if not key.startswith(GUEST_PREFIX):
            raise _ApiError(403, f"Guests can only change keys that start with “{GUEST_PREFIX}”")
        if value is not None and len(value.encode()) > GUEST_MAX_VALUE:
            raise _ApiError(400, f"Guest values are limited to {GUEST_MAX_VALUE} bytes")

    async def check_guest_quota(s: Session, key: str) -> None:
        if s.role != "guest":
            return
        keys, _ = await kv.scan(prefix=GUEST_PREFIX, limit=1000)
        if len(keys) >= GUEST_MAX_KEYS and all(k != key for k, _ in keys):
            raise _ApiError(429, "The demo store is full. It resets every 30 minutes.")

    def client_key(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def current(request: Request) -> Session | None:
        return sessions.get(request.cookies.get(COOKIE))

    def require_session(request: Request) -> Session:
        s = current(request)
        if s is None:
            raise _ApiError(401, "Sign in to continue")
        return s

    def require_write(request: Request) -> Session:
        s = require_session(request)
        if cfg.read_only:
            raise _ApiError(403, "This dashboard is read-only")
        _check_csrf(request, s)
        return s

    def _check_csrf(request: Request, s: Session) -> None:
        origin = request.headers.get("origin")
        if origin is not None:
            expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
            if origin != expected:
                raise _ApiError(403, "Cross-origin request blocked")
        token = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(token.encode(), s.csrf.encode()):
            raise _ApiError(403, "Missing or invalid CSRF token")

    async def json_body(request: Request) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise _ApiError(415, "Send JSON (Content-Type: application/json)")
        try:
            body = json.loads(await request.body())
        except (ValueError, UnicodeDecodeError) as e:
            raise _ApiError(400, "Request body is not valid JSON") from e
        if not isinstance(body, dict):
            raise _ApiError(400, "Request body must be a JSON object")
        return body

    def str_field(body: dict[str, Any], name: str, *, allow_empty: bool = False, max_len: int = 1024) -> str:
        v = body.get(name)
        if not isinstance(v, str) or (not v and not allow_empty) or len(v.encode()) > max_len:
            raise _ApiError(400, f"'{name}' must be a non-empty string of at most {max_len} bytes")
        return v

    def encode_value(v: bytes) -> dict[str, Any]:
        try:
            return {"value": v.decode("utf-8"), "encoding": "utf-8", "size": len(v)}
        except UnicodeDecodeError:
            return {"value": base64.b64encode(v).decode(), "encoding": "base64", "size": len(v)}

    def api(fn: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
        async def wrapper(request: Request) -> Response:
            try:
                resp = await fn(request)
            except _ApiError as e:
                resp = JSONResponse({"error": e.message}, status_code=e.status)
            except grpc.aio.AioRpcError as e:
                code = e.code()
                if code == grpc.StatusCode.INVALID_ARGUMENT:
                    resp = JSONResponse({"error": e.details() or "Invalid request"}, status_code=400)
                elif code == grpc.StatusCode.PERMISSION_DENIED:
                    resp = JSONResponse(
                        {"error": "The dashboard's certificate may not do this"}, status_code=403
                    )
                else:
                    log.warning("cluster call failed: %s", code.name)
                    resp = JSONResponse(
                        {"error": "The cluster is unavailable. Try again in a moment."}, status_code=503
                    )
            except Exception:
                log.exception("unhandled dashboard error")  # details stay in server logs
                resp = JSONResponse({"error": "Something went wrong on the server"}, status_code=500)
            resp.headers["cache-control"] = "no-store"
            return resp

        return wrapper

    # -- auth ----------------------------------------------------------------

    @api
    async def session_info(request: Request) -> Response:
        s = current(request)
        if s is None:
            return JSONResponse({"authenticated": False, "guestAvailable": cfg.guest})
        return JSONResponse(perms(s))

    @api
    async def login(request: Request) -> Response:
        who = client_key(request)
        if throttle.blocked(who):
            raise _ApiError(429, "Too many failed sign-ins. Wait 15 minutes and try again.")
        body = await json_body(request)
        if body.get("guest") is True:
            if not cfg.guest:
                raise _ApiError(403, "Guest access is turned off")
            if guest_throttle.blocked(who):
                raise _ApiError(429, "Too many guest sessions from your network. Try again later.")
            guest_throttle.failure(who)  # counts session creations per address
            role = "guest"
        else:
            password = body.get("password")
            if not isinstance(password, str) or len(password) > 1024:
                raise _ApiError(400, "Enter your password")
            ok = await asyncio.to_thread(verify_password, password, cfg.password_hash)
            if not ok:
                throttle.failure(who)
                await asyncio.sleep(0.4)
                raise _ApiError(401, "That password is incorrect")
            throttle.success(who)
            role = "admin"
        sessions.delete(request.cookies.get(COOKIE))  # rotate: no session fixation
        s = sessions.create(role)
        resp = JSONResponse(perms(s))
        resp.set_cookie(
            COOKIE,
            s.sid,
            httponly=True,
            secure=cfg.secure_cookies,
            samesite="strict",
            path="/",
            max_age=int(sessions.absolute_timeout),
        )
        return resp

    @api
    async def logout(request: Request) -> Response:
        s = require_session(request)
        _check_csrf(request, s)
        sessions.delete(s.sid)
        resp = JSONResponse({"authenticated": False})
        resp.delete_cookie(COOKIE, path="/", secure=cfg.secure_cookies, httponly=True, samesite="strict")
        return resp

    # -- cluster ---------------------------------------------------------------

    @api
    async def cluster(request: Request) -> Response:
        require_session(request)
        return JSONResponse(poller.snapshot or {"nodes": [], "events": []})

    async def stream(request: Request) -> Response:
        if current(request) is None:
            return JSONResponse({"error": "Sign in to continue"}, status_code=401)
        sid = request.cookies.get(COOKIE)

        async def events() -> AsyncIterator[bytes]:
            sent = -1
            while not await request.is_disconnected():
                if sessions.get(sid) is None:
                    yield b"event: expired\ndata: {}\n\n"
                    return
                if poller.version != sent and poller.snapshot:
                    sent = poller.version
                    yield b"data: " + json.dumps(poller.snapshot).encode() + b"\n\n"
                else:
                    yield b": keep-alive\n\n"
                await poller.wait_changed(max_wait=10)

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    # -- keys -----------------------------------------------------------------

    @api
    async def list_keys(request: Request) -> Response:
        require_session(request)
        q = request.query_params
        prefix, after = q.get("prefix", ""), q.get("after", "")
        try:
            limit = int(q.get("limit", "50"))
        except ValueError as e:
            raise _ApiError(400, "limit must be a number") from e
        if len(prefix) > 1024 or len(after) > 1024 or not 1 <= limit <= 200:
            raise _ApiError(400, "Invalid prefix, cursor or limit")
        keys, more = await kv.scan(prefix=prefix, start_after=after, limit=limit)
        return JSONResponse({"keys": [{"key": k, "size": n} for k, n in keys], "more": more})

    @api
    async def get_key(request: Request) -> Response:
        require_session(request)
        key = request.query_params.get("key", "")
        if not key or len(key.encode()) > 1024:
            raise _ApiError(400, "Give a key of 1 to 1024 bytes")
        v = await kv.get(key)
        if v is None:
            return JSONResponse({"found": False, "key": key}, status_code=404)
        return JSONResponse({"found": True, "key": key, **encode_value(v)})

    @api
    async def put_key(request: Request) -> Response:
        s = require_write(request)
        body = await json_body(request)
        key = str_field(body, "key")
        value = str_field(body, "value", allow_empty=True, max_len=1024 * 1024)
        check_key_allowed(s, key, value)
        await check_guest_quota(s, key)
        prev = await kv.put(key, value.encode())
        return JSONResponse({"saved": True, "hadPrevious": prev is not None})

    @api
    async def delete_key(request: Request) -> Response:
        s = require_write(request)
        body = await json_body(request)
        key = str_field(body, "key")
        check_key_allowed(s, key)
        deleted = await kv.delete(key)
        return JSONResponse({"deleted": deleted})

    @api
    async def cas_key(request: Request) -> Response:
        s = require_write(request)
        body = await json_body(request)
        key = str_field(body, "key")
        new = str_field(body, "value", allow_empty=True, max_len=1024 * 1024)
        check_key_allowed(s, key, new)
        await check_guest_quota(s, key)
        expected_raw = body.get("expected")
        if expected_raw is not None and (
            not isinstance(expected_raw, str) or len(expected_raw) > 1024 * 1024
        ):
            raise _ApiError(400, "'expected' must be a string, or null for 'key must not exist'")
        swapped = await kv.compare_and_swap(
            key, None if expected_raw is None else expected_raw.encode(), new.encode()
        )
        return JSONResponse({"swapped": swapped})

    @api
    async def start_loadtest(request: Request) -> Response:
        s = require_write(request)
        if not loadtest.available:
            raise _ApiError(403, "Load testing is turned off for this dashboard")
        if s.role == "guest":
            wait = CHAOS_COOLDOWN - (time.monotonic() - chaos["load_last"])
            if wait > 0 and not loadtest.running:
                raise _ApiError(429, f"Another visitor just ran a load test. Try again in {int(wait) + 1}s.")
        body = await json_body(request)
        duration, workers, ratio = (
            body.get("duration", 20),
            body.get("workers", 16),
            body.get("writeRatio", 0.5),
        )
        if not (isinstance(duration, int) and isinstance(workers, int) and isinstance(ratio, int | float)):
            raise _ApiError(400, "duration and workers must be whole numbers; writeRatio a number")
        if s.role == "guest" and (duration > GUEST_LOAD["duration"] or workers > GUEST_LOAD["workers"]):
            raise _ApiError(
                400, f"Guests can run up to {GUEST_LOAD['workers']} clients for {GUEST_LOAD['duration']}s"
            )
        try:
            loadtest.start(duration, workers, float(ratio))
            chaos["load_last"] = time.monotonic()
        except ValueError as e:
            raise _ApiError(400, "Use 1-60 seconds, 1-32 clients and a write ratio between 0 and 1") from e
        except RuntimeError as e:
            raise _ApiError(409, str(e).capitalize()) from e
        return JSONResponse(loadtest.state())

    @api
    async def isolate_node(request: Request) -> Response:
        s = require_write(request)
        if isolate is None:
            raise _ApiError(403, "Failure testing is turned off for this dashboard")
        body = await json_body(request)
        node = str_field(body, "node", max_len=64)
        seconds = body.get("seconds", 10)
        limit = 15 if s.role == "guest" else 30
        if not isinstance(seconds, int) or not 1 <= seconds <= limit:
            raise _ApiError(400, f"Choose between 1 and {limit} seconds")
        wait = CHAOS_COOLDOWN - (time.monotonic() - chaos["last"])
        if wait > 0:
            raise _ApiError(429, f"A failure test just ran. Try again in {int(wait) + 1}s.")
        addr = poller.address_of(node)
        if addr is None:
            raise _ApiError(404, "Unknown node")
        await isolate(addr, seconds)
        chaos["last"] = time.monotonic()
        poller.add_event("down", f"Failure test: {node} cut off from the network for {seconds}s")
        return JSONResponse({"isolated": node, "seconds": seconds})

    @api
    async def stop_loadtest(request: Request) -> Response:
        require_write(request)
        await loadtest.stop()
        return JSONResponse(loadtest.state())

    async def healthz(request: Request) -> Response:
        return Response("ok", media_type="text/plain")

    # -- static frontend -------------------------------------------------------

    static_root = cfg.static_dir.resolve() if cfg.static_dir else None

    async def frontend(request: Request) -> Response:
        if static_root is None or not (static_root / "index.html").is_file():
            return Response(
                "Dashboard frontend not built. Run: make dashboard-build",
                status_code=503,
                media_type="text/plain",
            )
        rel = request.path_params.get("path", "")
        target = (static_root / rel).resolve()
        # Path traversal guard: only files inside the build directory.
        if (
            rel
            and target.is_file()
            and target.is_relative_to(static_root)
            and not target.name.endswith(".map")
        ):
            resp = FileResponse(target, media_type=mimetypes.guess_type(target.name)[0])
            if rel.startswith("assets/"):
                resp.headers["cache-control"] = "public, max-age=31536000, immutable"  # hashed names
            return resp
        resp = FileResponse(static_root / "index.html", media_type="text/html")
        resp.headers["cache-control"] = "no-cache"
        return resp

    async def reset_demo_data() -> None:
        """Public demo hygiene: wipe guest and load-test keys periodically."""
        while True:
            await asyncio.sleep(RESET_INTERVAL)
            removed = 0
            for prefix in (GUEST_PREFIX, "loadtest:"):
                try:
                    while True:
                        keys, more = await kv.scan(prefix=prefix, limit=500)
                        for k, _ in keys:
                            await kv.delete(k)
                            removed += 1
                        if not more:
                            break
                except Exception:
                    log.warning("demo reset failed", exc_info=True)
            if removed:
                poller.add_event("load", f"Demo data reset: removed {removed} guest and load-test keys")

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        poller.start()
        janitor = asyncio.get_running_loop().create_task(reset_demo_data()) if cfg.guest else None
        yield
        await loadtest.stop()
        await poller.stop()
        if janitor:
            janitor.cancel()

    routes = [
        Route("/healthz", healthz),
        Route("/api/session", session_info),
        Route("/api/login", login, methods=["POST"]),
        Route("/api/logout", logout, methods=["POST"]),
        Route("/api/cluster", cluster),
        Route("/api/stream", stream),
        Route("/api/keys", list_keys),
        Route("/api/kv", get_key, methods=["GET"]),
        Route("/api/kv", put_key, methods=["PUT"]),
        Route("/api/kv/delete", delete_key, methods=["POST"]),
        Route("/api/kv/cas", cas_key, methods=["POST"]),
        Route("/api/loadtest", start_loadtest, methods=["POST"]),
        Route("/api/loadtest/stop", stop_loadtest, methods=["POST"]),
        Route("/api/chaos/isolate", isolate_node, methods=["POST"]),
        Route("/api/{rest:path}", api(_not_found)),
        Route("/{path:path}", frontend),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.poller = poller
    app.state.sessions = sessions
    app.add_middleware(SecurityMiddleware)
    return app


async def _not_found(request: Request) -> Response:
    raise _ApiError(404, "No such endpoint")
