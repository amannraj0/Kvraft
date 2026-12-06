#!/usr/bin/env bash
# Generate a private CA plus node, client and read-only certificates for a
# local/dev KVRaft cluster. Production clusters should use their own PKI
# (e.g. Vault, cert-manager) - the server only needs PEM files.
#
#   usage: scripts/gen-certs.sh [out_dir] [num_nodes]
set -euo pipefail

OUT="${1:-deploy/certs}"
NODES="${2:-3}"
DAYS=825
mkdir -p "$OUT"
umask 077   # private keys readable only by the owner

# PKCS#8 EC P-256 keys: readable by Python (BoringSSL), Go crypto/tls and Java (Netty).
gen_key() { openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$1" 2>/dev/null; }

if [[ ! -f "$OUT/ca.key" ]]; then
  gen_key "$OUT/ca.key"
  openssl req -x509 -new -key "$OUT/ca.key" -sha256 -days 3650 \
    -subj "/O=KVRaft/CN=KVRaft Dev CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "$OUT/ca.pem"
fi

issue() {  # issue <name> <san>
  local name="$1" san="$2" ext
  ext="$(mktemp)"
  cat >"$ext" <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth,clientAuth
subjectAltName=$san
EXT
  gen_key "$OUT/$name.key"
  openssl req -new -key "$OUT/$name.key" -subj "/O=KVRaft/CN=$name" -out "$OUT/$name.csr"
  openssl x509 -req -in "$OUT/$name.csr" -CA "$OUT/ca.pem" -CAkey "$OUT/ca.key" -CAcreateserial \
    -days "$DAYS" -sha256 -extfile "$ext" -out "$OUT/$name.pem" 2>/dev/null
  rm -f "$OUT/$name.csr" "$ext"
  echo "issued $name"
}

for i in $(seq 1 "$NODES"); do
  issue "node-$i" "DNS:node-$i,DNS:localhost,IP:127.0.0.1"
done
issue "client-admin" "DNS:client-admin"
issue "reader-dashboard" "DNS:reader-dashboard"
issue "admin-dashboard" "DNS:admin-dashboard"

# Certificates are public; keys stay private. The CA key should not be
# deployed to any node - keep it offline.
chmod 644 "$OUT"/*.pem
chmod 600 "$OUT"/*.key
echo "certificates written to $OUT"
