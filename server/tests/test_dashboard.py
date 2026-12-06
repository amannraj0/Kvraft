"""Security and behaviour tests for the dashboard backend (BFF)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from kvraft.dashboard.app import COOKIE, SECURITY_HEADERS, DashboardConfig, create_app
from kvraft.dashboard.auth import hash_password, verify_password
from kvraft.v1 import kvraft_pb2 as pb

PASSWORD = "correct horse battery staple"
HASH = hash_password(PASSWORD)
BASE = "https://dash.test"


class FakeKV:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {"greeting": b"hello", "bin": b"\xff\x00"}

    async def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    async def put(self, key: str, value: bytes) -> bytes | None:
        prev = self.data.get(key)
        self.data[key] = value
        return prev

    async def delete(self, key: str) -> bool:
        return self.data.pop(key, None) is not None

    async def compare_and_swap(self, key: str, expected: bytes | None, new: bytes) -> bool:
        if self.data.get(key) != expected:
            return False
        self.data[key] = new
        return True

    async def scan(self, prefix: str = "", start_after: str = "", limit: int = 100):  # type: ignore[no-untyped-def]
        keys = sorted(k for k in self.data if k.startswith(prefix) and k > start_after)
        return [(k, len(self.data[k])) for k in keys[:limit]], len(keys) > limit

    async def close(self) -> None:
        return None

    async def status(self, addr: str) -> pb.StatusResponse:
        i = addr.rsplit(":", 1)[1][-1]
        return pb.StatusResponse(
            node_id=f"node-{i}",
            role="leader" if i == "1" else "follower",
            term=3,
            leader_id="node-1",
            leader_address="10.0.0.1:7000",
            commit_index=42,
            last_applied=42,
            last_log_index=42,
            key_count=2,
        )


def make(
    tmp_path: Path,
    read_only: bool = False,
    load: bool = False,
    guest: bool = False,
    chaos: list | None = None,
) -> tuple[TestClient, FakeKV]:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>KVRaft</title>")
    (static / "assets" / "app-abc123.js").write_text("console.log(1)")
    (static / "assets" / "app-abc123.js.map").write_text("{}")
    (tmp_path / "secret.txt").write_text("do not serve")
    kv = FakeKV()
    cfg = DashboardConfig(
        addresses=["10.0.0.1:7001", "10.0.0.2:7002", "10.0.0.3:7003"],
        password_hash=HASH,
        static_dir=static,
        read_only=read_only,
        guest=guest,
    )
    factory = (lambda: kv) if load else None

    async def isolate(addr: str, seconds: int) -> None:
        assert chaos is not None
        chaos.append((addr, seconds))

    app = create_app(
        cfg, kv, poll_interval=0.05, make_client=factory, isolate=isolate if chaos is not None else None
    )
    return TestClient(app, base_url=BASE), kv


@pytest.fixture
def client(tmp_path: Path) -> Iterator[tuple[TestClient, FakeKV]]:
    c, kv = make(tmp_path)
    with c:
        yield c, kv


def login(c: TestClient) -> str:
    r = c.post("/api/login", json={"password": PASSWORD})
    assert r.status_code == 200, r.text
    return str(r.json()["csrf"])


def test_password_hashing() -> None:
    assert verify_password(PASSWORD, HASH)
    assert not verify_password("wrong password!!", HASH)
    assert not verify_password(PASSWORD, "garbage")
    assert hash_password(PASSWORD) != HASH  # salted
    with pytest.raises(ValueError):
        hash_password("short")


def test_security_headers_on_every_response(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    for path in ["/", "/api/session", "/api/cluster", "/healthz", "/assets/app-abc123.js"]:
        r = c.get(path)
        for name, value in SECURITY_HEADERS.items():
            assert r.headers.get(name) == value, (path, name)
        assert "server" not in r.headers


def test_api_requires_sign_in(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    for path in ["/api/cluster", "/api/keys", "/api/kv?key=greeting", "/api/stream"]:
        assert c.get(path).status_code == 401, path
    assert c.put("/api/kv", json={"key": "a", "value": "b"}).status_code == 401


def test_login_sets_hardened_cookie(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    r = c.post("/api/login", json={"password": PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert cookie.startswith(COOKIE.lower() + "=")
    for attr in ["httponly", "secure", "samesite=strict", "path=/"]:
        assert attr in cookie
    assert "domain=" not in cookie
    assert PASSWORD not in r.text and "scrypt" not in r.text


def test_wrong_password_and_lockout(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    for _ in range(5):
        assert c.post("/api/login", json={"password": "nope nope nope"}).status_code == 401
    r = c.post("/api/login", json={"password": PASSWORD})
    assert r.status_code == 429, "correct password must still be refused while locked out"


def test_session_rotates_on_login(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    login(c)
    first = c.cookies.get(COOKIE)
    login(c)
    assert c.cookies.get(COOKIE) != first
    c.cookies.set(COOKIE, first or "", domain="dash.test")
    assert c.get("/api/cluster").status_code == 401, "old session id must be dead"


def test_cluster_snapshot_hides_addresses(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    login(c)
    app = c.app
    import time

    for _ in range(50):
        if app.state.poller.snapshot:  # type: ignore[attr-defined]
            break
        time.sleep(0.05)
    r = c.get("/api/cluster")
    body = r.text
    assert r.json()["leaderId"] == "node-1" and r.json()["healthy"] is True
    assert "10.0.0" not in body and "7000" not in body, "internal addresses must not reach the browser"


def test_read_and_write_keys(client: tuple[TestClient, FakeKV]) -> None:
    c, kv = client
    csrf = login(c)
    h = {"x-csrf-token": csrf}
    assert c.get("/api/kv", params={"key": "greeting"}).json()["value"] == "hello"
    assert c.get("/api/kv", params={"key": "bin"}).json()["encoding"] == "base64"
    assert c.get("/api/kv", params={"key": "missing"}).status_code == 404
    assert c.put("/api/kv", json={"key": "new", "value": "v"}, headers=h).json() == {
        "saved": True,
        "hadPrevious": False,
    }
    assert kv.data["new"] == b"v"
    assert c.post("/api/kv/cas", json={"key": "new", "expected": "v", "value": "w"}, headers=h).json()[
        "swapped"
    ]
    assert c.post("/api/kv/delete", json={"key": "new"}, headers=h).json() == {"deleted": True}
    keys = c.get("/api/keys", params={"prefix": "g"}).json()
    assert keys == {"keys": [{"key": "greeting", "size": 5}], "more": False}


def test_writes_require_csrf_token(client: tuple[TestClient, FakeKV]) -> None:
    c, kv = client
    login(c)
    r = c.put("/api/kv", json={"key": "x", "value": "y"})
    assert r.status_code == 403 and "x" not in kv.data
    r = c.put("/api/kv", json={"key": "x", "value": "y"}, headers={"x-csrf-token": "forged"})
    assert r.status_code == 403


def test_cross_origin_writes_blocked(client: tuple[TestClient, FakeKV]) -> None:
    c, kv = client
    csrf = login(c)
    r = c.put(
        "/api/kv",
        json={"key": "x", "value": "y"},
        headers={"x-csrf-token": csrf, "origin": "https://evil.example"},
    )
    assert r.status_code == 403 and "x" not in kv.data


def test_input_validation(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    h = {"x-csrf-token": login(c)}
    assert c.put("/api/kv", content=b"key=x", headers={**h, "content-type": "text/plain"}).status_code == 415
    assert (
        c.put("/api/kv", content=b"{bad", headers={**h, "content-type": "application/json"}).status_code
        == 400
    )
    assert c.put("/api/kv", json={"key": "", "value": "x"}, headers=h).status_code == 400
    assert c.put("/api/kv", json={"key": 5, "value": "x"}, headers=h).status_code == 400
    assert c.get("/api/keys", params={"limit": "100000"}).status_code == 400
    big = b'{"key":"k","value":"' + b"x" * (3 * 1024 * 1024) + b'"}'
    assert c.put("/api/kv", content=big, headers={**h, "content-type": "application/json"}).status_code == 413


def test_read_only_mode(tmp_path: Path) -> None:
    c, kv = make(tmp_path, read_only=True)
    with c:
        csrf = login(c)
        assert c.get("/api/session").json()["readOnly"] is True
        r = c.put("/api/kv", json={"key": "x", "value": "y"}, headers={"x-csrf-token": csrf})
        assert r.status_code == 403 and "x" not in kv.data
        assert c.get("/api/kv", params={"key": "greeting"}).status_code == 200


def test_static_files_safe(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    assert c.get("/assets/app-abc123.js").headers["cache-control"].startswith("public")
    assert c.get("/assets/app-abc123.js.map").text.startswith("<!doctype"), "source maps are never served"
    for evil in ["/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"]:
        assert "do not serve" not in c.get(evil).text
    assert c.get("/some/spa/route").text.startswith("<!doctype")  # SPA fallback


def test_errors_do_not_leak_internals(client: tuple[TestClient, FakeKV]) -> None:
    c, kv = client
    login(c)

    async def boom(key: str) -> bytes | None:
        raise RuntimeError("secret internal detail /etc/kvraft/key.pem")

    kv.get = boom  # type: ignore[method-assign]
    r = c.get("/api/kv", params={"key": "x"})
    assert r.status_code == 500 and "secret" not in r.text and "key.pem" not in r.text
    assert c.get("/api/nope").status_code == 404


def test_logout(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    csrf = login(c)
    assert c.post("/api/logout", headers={"x-csrf-token": csrf}).status_code == 200
    assert c.get("/api/cluster").status_code == 401


def test_load_test_runs_and_is_bounded(tmp_path: Path) -> None:
    import time

    c, kv = make(tmp_path, load=True)
    with c:
        csrf = login(c)
        assert c.get("/api/session").json()["loadTest"] is True
        assert c.post("/api/loadtest", json={"duration": 1, "workers": 2}).status_code == 403  # no CSRF
        h = {"x-csrf-token": csrf}
        for bad in [
            {"duration": 0},
            {"duration": 999},
            {"workers": 1000},
            {"writeRatio": 2},
            {"duration": "5"},
        ]:
            assert c.post("/api/loadtest", json=bad, headers=h).status_code == 400, bad
        r = c.post("/api/loadtest", json={"duration": 1, "workers": 2, "writeRatio": 1.0}, headers=h)
        assert r.status_code == 200 and r.json()["running"] is True
        assert c.post("/api/loadtest", json={"duration": 1}, headers=h).status_code == 409  # one at a time
        for _ in range(60):
            snap = c.get("/api/cluster").json()
            if snap.get("loadTest", {}).get("last"):
                break
            time.sleep(0.05)
        last = snap["loadTest"]["last"]
        assert last["ops"] > 0 and last["errors"] == 0
        assert all(k.startswith("loadtest:") for k in kv.data if k not in ("greeting", "bin"))
        assert snap["latencyHistory"], "read-latency probe should be recorded"
        assert any("Load test finished" in e["text"] for e in snap["events"])


def test_load_test_disabled_in_read_only(tmp_path: Path) -> None:
    c, _ = make(tmp_path, read_only=True, load=True)
    with c:
        csrf = login(c)
        assert c.get("/api/session").json()["loadTest"] is False
        r = c.post("/api/loadtest", json={"duration": 1}, headers={"x-csrf-token": csrf})
        assert r.status_code == 403


def test_guest_access_is_off_by_default(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    assert c.get("/api/session").json() == {"authenticated": False, "guestAvailable": False}
    assert c.post("/api/login", json={"guest": True}).status_code == 403


def test_guest_mode_limits(tmp_path: Path) -> None:
    c, kv = make(tmp_path, guest=True, load=True)
    with c:
        assert c.get("/api/session").json()["guestAvailable"] is True
        r = c.post("/api/login", json={"guest": True})
        assert r.status_code == 200 and r.json()["role"] == "guest" and r.json()["writePrefix"] == "guest:"
        h = {"x-csrf-token": r.json()["csrf"]}
        assert c.get("/api/kv", params={"key": "greeting"}).status_code == 200  # can read
        assert c.put("/api/kv", json={"key": "greeting", "value": "x"}, headers=h).status_code == 403
        assert c.post("/api/kv/delete", json={"key": "greeting"}, headers=h).status_code == 403
        assert kv.data["greeting"] == b"hello"
        assert c.put("/api/kv", json={"key": "guest:me", "value": "hi"}, headers=h).status_code == 200
        assert c.put("/api/kv", json={"key": "guest:big", "value": "x" * 2000}, headers=h).status_code == 400
        for i in range(500):
            kv.data[f"guest:{i:04d}"] = b"x"
        assert c.put("/api/kv", json={"key": "guest:new", "value": "x"}, headers=h).status_code == 429
        assert c.put("/api/kv", json={"key": "guest:me", "value": "update"}, headers=h).status_code == 200
        r = c.post("/api/loadtest", json={"duration": 60, "workers": 32}, headers=h)
        assert r.status_code == 400  # over guest caps


def test_failure_test_endpoint(tmp_path: Path) -> None:
    import time

    calls: list = []
    c, _ = make(tmp_path, chaos=calls)
    with c:
        h = {"x-csrf-token": login(c)}
        for _ in range(50):
            if c.app.state.poller.snapshot:  # type: ignore[attr-defined]
                break
            time.sleep(0.05)
        assert (
            c.post("/api/chaos/isolate", json={"node": "node-2", "seconds": 99}, headers=h).status_code == 400
        )
        assert c.post("/api/chaos/isolate", json={"node": "node-9"}, headers=h).status_code == 404
        r = c.post("/api/chaos/isolate", json={"node": "node-2", "seconds": 5}, headers=h)
        assert r.status_code == 200 and calls == [("10.0.0.2:7002", 5)]
        assert c.post("/api/chaos/isolate", json={"node": "node-3"}, headers=h).status_code == 429  # cooldown
        assert "10.0.0" not in r.text


def test_failure_test_disabled_without_admin_certificate(client: tuple[TestClient, FakeKV]) -> None:
    c, _ = client
    h = {"x-csrf-token": login(c)}
    assert c.get("/api/session").json()["isolate"] is False
    assert c.post("/api/chaos/isolate", json={"node": "node-1"}, headers=h).status_code == 403
