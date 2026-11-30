#!/usr/bin/env bash
# EXP-001 — Local CA and server certificate for the local Zulip (zulip.localhost).
#
# Why: the docker-zulip "self-signed" certificate only covers CN/SAN=localhost,
# while the realm is served as zulip.localhost, so strict TLS verification fails.
# This script creates a local CA (private, never in Git), issues a certificate
# for zulip.localhost and switches docker-zulip to CERTIFICATES=manual.
#
# Default: dry run (prints what would be done). `--apply` performs it, which
# recreates the zulip container (~1 min of unavailability). Data volumes are
# untouched; the previous self-signed certificate is kept (rollback: set
# CERTIFICATES back to "self-signed" in compose.override.yaml and `up -d`).
set -euo pipefail
umask 077
apply=false
[[ "${1:-}" == "--apply" ]] && apply=true

state="${XDG_DATA_HOME:-$HOME/.local/share}/castor-forge/zulip"
up="$state/upstream"
tls="$state/tls"
host="zulip.localhost"
dc() { (cd "$up" && docker compose -p forge-zulip "$@"); }
run() { if $apply; then "$@"; else printf 'DRY-RUN:'; printf ' %q' "$@"; echo; fi; }

[[ -f "$up/compose.override.yaml" ]] || { echo "No docker-zulip state at $up" >&2; exit 3; }
grep -q "SETTING_EXTERNAL_HOST: \"$host\"" "$up/compose.override.yaml" \
  || { echo "EXTERNAL_HOST is not $host; refusing." >&2; exit 3; }

if [[ ! -f "$tls/ca.key" ]]; then
  run mkdir -p "$tls"
  run openssl req -x509 -new -nodes -newkey ec -pkeyopt ec_paramgen_curve:P-256 \
    -keyout "$tls/ca.key" -out "$tls/ca.crt" -days 3650 -subj "/CN=Castor Forge Local CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash"
else
  echo "Reusing existing local CA $tls/ca.crt"
fi

if $apply; then
  cat > "$tls/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:$host,DNS:localhost,IP:127.0.0.1,IP:::1
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
fi
run openssl req -new -nodes -newkey ec -pkeyopt ec_paramgen_curve:P-256 \
  -keyout "$tls/zulip.key" -out "$tls/zulip.csr" -subj "/CN=$host"
run openssl x509 -req -in "$tls/zulip.csr" -CA "$tls/ca.crt" -CAkey "$tls/ca.key" -CAcreateserial \
  -out "$tls/zulip.crt" -days 825 -extfile "$tls/server.ext"
if $apply; then cat "$tls/zulip.crt" "$tls/ca.crt" > "$tls/zulip.combined-chain.crt"; fi

run dc exec -T zulip mkdir -p /data/certs/manual
run dc cp "$tls/zulip.key" zulip:/data/certs/manual/zulip.key
run dc cp "$tls/zulip.combined-chain.crt" zulip:/data/certs/manual/zulip.combined-chain.crt
run dc exec -T zulip chmod 600 /data/certs/manual/zulip.key

backup="$up/compose.override.yaml.bak-$(date +%Y%m%dT%H%M%S)"
run cp -p "$up/compose.override.yaml" "$backup"
run sed -i 's/CERTIFICATES: "self-signed"/CERTIFICATES: "manual"/' "$up/compose.override.yaml"
run dc up -d --wait --wait-timeout 300 zulip

if $apply; then
  curl -fsS --cacert "$tls/ca.crt" "https://$host/api/v1/server_settings" >/dev/null
  echo "TLS OK: https://$host verified with $tls/ca.crt"
  echo "export ZULIP_CA_BUNDLE=$tls/ca.crt"
fi
