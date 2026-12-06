#!/usr/bin/env bash
# Start a 3-node TLS cluster as local processes (no Docker needed).
# Stop it with Ctrl-C.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -f deploy/certs/ca.pem ]] || scripts/gen-certs.sh deploy/certs 3
export PYTHONPATH="server/src${PYTHONPATH:+:$PYTHONPATH}"
pids=()
for i in 1 2 3; do
  python3 -m kvraft --config "deploy/local/node-$i.toml" &
  pids+=($!)
done
trap 'kill "${pids[@]}" 2>/dev/null; wait' INT TERM EXIT
echo "cluster up: 127.0.0.1:7001-7003 (metrics on :9101-9103)"
wait
