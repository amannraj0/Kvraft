#!/usr/bin/env bash
# One-time setup of a public KVRaft demo on a fresh Ubuntu 22.04/24.04 server
# (e.g. an Oracle Cloud Always Free Ampere VM). Run from the repository root:
#
#   sudo deploy/cloud/setup.sh kvraft-yourname.duckdns.org you@example.com
#
# It installs Docker, opens ports 80/443 in the host firewall, creates the
# cluster's private CA and certificates, asks for an admin password, and
# starts 3 Raft nodes + the dashboard + Caddy (HTTPS).
set -euo pipefail

DOMAIN="${1:?usage: setup.sh <domain> <email-for-lets-encrypt>}"
EMAIL="${2:?usage: setup.sh <domain> <email-for-lets-encrypt>}"
cd "$(dirname "$0")/../.."

if [[ $EUID -ne 0 ]]; then echo "run with sudo" >&2; exit 1; fi

echo "==> Installing Docker, OpenSSL and the firewall tools"
apt-get update -y
apt-get install -y docker.io docker-compose-v2 openssl python3 iptables-persistent
systemctl enable --now docker

echo "==> Opening ports 80 and 443 (SSH stays open; everything else stays closed)"
for port in 80 443; do
  iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp --dport "$port" -j ACCEPT
done
iptables -C INPUT -p udp --dport 443 -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p udp --dport 443 -j ACCEPT
netfilter-persistent save

echo "==> Creating the cluster's private CA and certificates"
[[ -f deploy/certs/ca.pem ]] || scripts/gen-certs.sh deploy/certs 3
# The CA key is only needed to issue certificates. Move it off the live tree.
if [[ -f deploy/certs/ca.key ]]; then
  install -d -m 700 /root/kvraft-ca && mv deploy/certs/ca.key /root/kvraft-ca/ && echo "   CA key moved to /root/kvraft-ca (keep a backup offline)"
fi

if [[ ! -f deploy/.env ]]; then
  echo "==> Choose the admin password for the dashboard (guests don't need one)"
  HASH=$(PYTHONPATH=server/src python3 -m kvraft.dashboard hash-password)
  umask 077
  cat > deploy/.env <<ENV
KVRAFT_DASHBOARD_PASSWORD_HASH=$HASH
KVRAFT_DOMAIN=$DOMAIN
KVRAFT_ACME_EMAIL=$EMAIL
ENV
fi

echo "==> Building and starting (first build takes a few minutes)"
docker compose --env-file deploy/.env -f deploy/docker-compose.yml -f deploy/cloud/docker-compose.public.yml \
  --profile dashboard up --build -d

echo
echo "Done. Open https://$DOMAIN in a minute or two (Caddy fetches the HTTPS certificate on first request)."
echo "Logs:   docker compose -f deploy/docker-compose.yml -f deploy/cloud/docker-compose.public.yml --profile dashboard logs -f"
