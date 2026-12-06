"""`kvraft-server --config node.toml` - run one cluster member."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import time

from kvraft.config import NodeConfig, load_config
from kvraft.grpc_server import GrpcTransport, Isolation, build_server
from kvraft.metrics import Metrics
from kvraft.raft import RaftNode
from kvraft.state_machine import KVStateMachine
from kvraft.storage import FileStorage


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
        out = {
            "ts": f"{ts}.{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out)


def _setup_logging(level: str, json_logs: bool) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        _JsonFormatter()
        if json_logs
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(level=level.upper(), handlers=[handler])


async def run(cfg: NodeConfig) -> None:
    isolation = Isolation()
    transport = GrpcTransport(cfg, isolation)
    storage = FileStorage(cfg.data_dir, fsync=cfg.fsync)
    node = RaftNode(cfg.node_id, list(cfg.other_peers), transport, storage, KVStateMachine(), cfg.raft)
    metrics = Metrics(node)
    server = build_server(node, cfg, metrics, isolation)
    await server.start()
    await node.start()
    if cfg.metrics_listen:
        metrics.serve(cfg.metrics_listen)
    logging.getLogger("kvraft").info("node %s serving on %s", cfg.node_id, cfg.listen)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()

    logging.getLogger("kvraft").info("shutting down")
    await server.stop(grace=2.0)
    await node.stop()
    await transport.close()


def main() -> None:
    ap = argparse.ArgumentParser(prog="kvraft-server")
    ap.add_argument("--config", required=True, help="path to node TOML config")
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--json-logs", action="store_true", help="structured JSON logs")
    args = ap.parse_args()
    _setup_logging(args.log_level, args.json_logs)
    try:
        cfg = load_config(args.config)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"invalid config: {e}", file=sys.stderr)
        sys.exit(2)
    asyncio.run(run(cfg))


if __name__ == "__main__":
    main()
