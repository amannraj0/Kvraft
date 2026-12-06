"""`kvraft-dashboard` - run the dashboard server, or hash a password for it.

Configuration comes from environment variables so secrets never sit in
command lines or files committed to git:

    KVRAFT_SERVERS                 comma-separated node addresses
    KVRAFT_CA / KVRAFT_CERT / KVRAFT_KEY   mTLS files for talking to the cluster
                                   (use a reader-* certificate for a read-only dashboard)
    KVRAFT_DASHBOARD_PASSWORD_HASH output of `kvraft-dashboard hash-password`
    KVRAFT_DASHBOARD_LISTEN        default 127.0.0.1:8080
    KVRAFT_DASHBOARD_TLS_CERT / KVRAFT_DASHBOARD_TLS_KEY   HTTPS for the dashboard itself
                                   (required unless listening on loopback)
    KVRAFT_DASHBOARD_READONLY      "1" disables writes in the UI and API
    KVRAFT_DASHBOARD_INSECURE_HTTP "1" allows plain HTTP on a non-loopback address. Only for
                                   containers whose port is published on 127.0.0.1 or that
                                   sit behind a TLS-terminating reverse proxy.
    KVRAFT_DASHBOARD_STATIC        built frontend directory (default: bundled)
    KVRAFT_DASHBOARD_GUEST         "1" lets visitors enter without a password, with guest limits
                                   (public demos; see docs/DEPLOY.md)
    KVRAFT_ADMIN_CERT / KVRAFT_ADMIN_KEY   an admin-* certificate; enables the "cut a node off
                                   the network" failure test
    KVRAFT_DASHBOARD_TRUST_PROXY   "1" when behind a reverse proxy (Caddy) that sets
                                   X-Forwarded-For/Proto; never expose the app port directly then
"""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from kvraft.dashboard.auth import hash_password


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    v = os.environ.get(name, default)
    if required and not v:
        print(f"error: {name} is not set", file=sys.stderr)
        sys.exit(2)
    return v or ""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _serve() -> None:
    import uvicorn

    from kvraft.client import KVClient
    from kvraft.dashboard.app import DashboardConfig, create_app

    def read(path: str) -> bytes:
        return Path(path).read_bytes()

    servers = _env("KVRAFT_SERVERS", "127.0.0.1:7001,127.0.0.1:7002,127.0.0.1:7003").split(",")
    ca, cert, key = _env("KVRAFT_CA"), _env("KVRAFT_CERT"), _env("KVRAFT_KEY")
    if not (ca and cert and key):
        print(
            "error: KVRAFT_CA, KVRAFT_CERT and KVRAFT_KEY are required (mTLS to the cluster)", file=sys.stderr
        )
        sys.exit(2)
    pw_hash = _env("KVRAFT_DASHBOARD_PASSWORD_HASH", required=True)
    listen = _env("KVRAFT_DASHBOARD_LISTEN", "127.0.0.1:8080")
    host, port = listen.rsplit(":", 1)
    tls_cert, tls_key = _env("KVRAFT_DASHBOARD_TLS_CERT"), _env("KVRAFT_DASHBOARD_TLS_KEY")
    plaintext_ok = _env("KVRAFT_DASHBOARD_INSECURE_HTTP") == "1"
    if not (tls_cert and tls_key) and not _is_loopback(host) and not plaintext_ok:
        print(
            "error: HTTPS (KVRAFT_DASHBOARD_TLS_CERT/KEY) is required when not listening on loopback",
            file=sys.stderr,
        )
        sys.exit(2)
    static = _env("KVRAFT_DASHBOARD_STATIC", str(Path(__file__).with_name("static")))

    ca_pem, cert_pem, key_pem = read(ca), read(cert), read(key)
    kv = KVClient(servers, ca=ca_pem, cert=cert_pem, key=key_pem, timeout=2.0, max_attempts=4)

    def make_client() -> KVClient:  # one session per load-test worker
        return KVClient(servers, ca=ca_pem, cert=cert_pem, key=key_pem, timeout=2.0, max_attempts=4)

    isolate: Callable[[str, int], Awaitable[object]] | None = None
    admin_cert, admin_key = _env("KVRAFT_ADMIN_CERT"), _env("KVRAFT_ADMIN_KEY")
    if admin_cert and admin_key:
        admin = KVClient(servers, ca=ca_pem, cert=read(admin_cert), key=read(admin_key), timeout=2.0)

        async def isolate_node(addr: str, seconds: int) -> object:
            return await admin.isolate(addr, seconds)

        isolate = isolate_node

    cfg = DashboardConfig(
        addresses=servers,
        password_hash=pw_hash,
        static_dir=Path(static),
        read_only=_env("KVRAFT_DASHBOARD_READONLY") == "1",
        guest=_env("KVRAFT_DASHBOARD_GUEST") == "1",
    )
    trust_proxy = _env("KVRAFT_DASHBOARD_TRUST_PROXY") == "1"
    app = create_app(cfg, kv, make_client=make_client, isolate=isolate)
    uvicorn.run(
        app,
        host=host,
        port=int(port),
        ssl_certfile=tls_cert or None,
        ssl_keyfile=tls_key or None,
        server_header=False,
        proxy_headers=trust_proxy,
        forwarded_allow_ips="*" if trust_proxy else None,
        log_level="info",
        access_log=False,
    )


def main() -> None:
    ap = argparse.ArgumentParser(prog="kvraft-dashboard", description="KVRaft web dashboard")
    ap.add_argument("command", nargs="?", default="serve", choices=["serve", "hash-password"])
    args = ap.parse_args()
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.command == "hash-password":
        pw = getpass.getpass("New dashboard password (12+ characters): ")
        if pw != getpass.getpass("Repeat password: "):
            print("error: passwords do not match", file=sys.stderr)
            sys.exit(1)
        try:
            print(hash_password(pw))
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            sys.exit(1)
        return
    _serve()


if __name__ == "__main__":
    main()
