#!/usr/bin/env bash
# EXP-001 — Local CA and TLS certificate for the local Zulip (zulip.localhost).
#
# The docker-zulip "self-signed" certificate covers only CN/SAN=localhost while
# the realm is served as zulip.localhost, so strict TLS verification fails.
# This script manages a private local CA (never in Git, never in the container)
# and a server certificate installed into the zulip data volume
# (/data/certs/manual, CERTIFICATES=manual).
#
# Files (under ${XDG_DATA_HOME:-~/.local/share}/castor-forge/zulip/tls, mode 0600):
#   ca.key ca.crt ca.srl                        local CA — back up together with upstream/.env
#   zulip.key zulip.crt zulip.combined-chain.crt   server certificate
#
# Subcommands:
#   issue              create the CA if absent; (re)issue the server cert if absent, expiring
#                      within 30 days or not valid for $ZULIP_HOST. Host files only.
#   install            copy the server cert into the zulip volume through a throw-away
#                      container (works before first start). Does not restart anything.
#   migrate [--apply]  switch an existing self-signed instance to the local CA: issue, install,
#                      back up and edit compose.override.yaml, recreate zulip (~1 min). Dry run by default.
#   renew [--apply]    issue + install + restart zulip if the served certificate must change.
#   rollback [--apply] restore the latest compose.override.yaml backup and recreate zulip.
#   verify             hosts resolution, strict TLS with the local CA, served cert == host cert.
set -euo pipefail
umask 077

ZULIP_HOST="${ZULIP_HOST:-zulip.localhost}"
state="${XDG_DATA_HOME:-$HOME/.local/share}/castor-forge/zulip"
up="$state/upstream"
tls="$state/tls"
ov="$up/compose.override.yaml"
dc() { (cd "$up" && docker compose -p forge-zulip "$@"); }
die() { echo "$*" >&2; exit "${2:-1}"; }

cert_ok() {
  [[ -f "$tls/zulip.crt" && -f "$tls/zulip.key" && -f "$tls/zulip.combined-chain.crt" ]] || return 1
  openssl x509 -checkend $((30*24*3600)) -noout -in "$tls/zulip.crt" >/dev/null || return 1
  openssl verify -CAfile "$tls/ca.crt" -x509_strict -verify_hostname "$ZULIP_HOST" "$tls/zulip.crt" >/dev/null 2>&1
}

issue() {
  command -v openssl >/dev/null || die "Missing prerequisite: openssl"
  mkdir -p "$tls"
  if [[ ! -f "$tls/ca.key" ]]; then
    openssl req -x509 -new -nodes -newkey ec -pkeyopt ec_paramgen_curve:P-256 \
      -keyout "$tls/ca.key" -out "$tls/ca.crt" -days 3650 -subj "/CN=Castor Forge Local CA" \
      -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
      -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -addext "subjectKeyIdentifier=hash" 2>/dev/null
    echo "Created local CA $tls/ca.crt"
  fi
  if cert_ok; then echo "Server certificate valid for $ZULIP_HOST."; return 0; fi
  local tmp; tmp=$(mktemp -d)
  cat > "$tmp/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:$ZULIP_HOST,DNS:localhost,IP:127.0.0.1,IP:::1
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
  openssl req -new -nodes -newkey ec -pkeyopt ec_paramgen_curve:P-256 \
    -keyout "$tmp/zulip.key" -out "$tmp/zulip.csr" -subj "/CN=$ZULIP_HOST" 2>/dev/null
  openssl x509 -req -in "$tmp/zulip.csr" -CA "$tls/ca.crt" -CAkey "$tls/ca.key" -CAserial "$tls/ca.srl" \
    -CAcreateserial -out "$tmp/zulip.crt" -days 825 -extfile "$tmp/server.ext" 2>/dev/null
  install -m 600 "$tmp/zulip.key" "$tls/zulip.key"
  install -m 600 "$tmp/zulip.crt" "$tls/zulip.crt"
  cat "$tmp/zulip.crt" "$tls/ca.crt" > "$tls/zulip.combined-chain.crt"
  rm -rf "$tmp"
  cert_ok || die "Issued certificate does not verify; aborting."
  echo "Issued server certificate for $ZULIP_HOST (825 days)."
}

install_cert() {
  cert_ok || die "No valid server certificate; run: $0 issue"
  dc run --rm --no-deps -T --entrypoint sh -v "$tls:/src:ro" zulip -c '
    set -e; mkdir -p /data/certs/manual
    cp /src/zulip.key /src/zulip.combined-chain.crt /data/certs/manual/
    chown zulip:zulip /data/certs/manual/zulip.key /data/certs/manual/zulip.combined-chain.crt
    chmod 600 /data/certs/manual/zulip.key /data/certs/manual/zulip.combined-chain.crt' >/dev/null
  echo "Installed server certificate into the zulip volume (/data/certs/manual)."
}

served_fp() {
  echo | openssl s_client -connect 127.0.0.1:443 -servername "$ZULIP_HOST" 2>/dev/null \
    | openssl x509 -noout -fingerprint -sha256 2>/dev/null
}

verify() {
  getent ahosts "$ZULIP_HOST" | grep -q '^127\.0\.0\.1' \
    || die "$ZULIP_HOST does not resolve to 127.0.0.1; add '127.0.0.1 $ZULIP_HOST' to /etc/hosts (manual, needs sudo)" 3
  curl -fsS --max-time 10 --cacert "$tls/ca.crt" "https://$ZULIP_HOST/api/v1/server_settings" >/dev/null \
    || die "Strict TLS verification of https://$ZULIP_HOST failed with $tls/ca.crt" 3
  [[ "$(served_fp)" == "$(openssl x509 -noout -fingerprint -sha256 -in "$tls/zulip.crt")" ]] \
    || die "Served certificate differs from $tls/zulip.crt; run: $0 renew --apply" 3
  echo "TLS OK: https://$ZULIP_HOST verified with $tls/ca.crt (served certificate matches host copy)."
  echo "export ZULIP_CA_BUNDLE=$tls/ca.crt"
}

migrate() {
  local apply=false; [[ "${1:-}" == "--apply" ]] && apply=true
  [[ -f "$ov" ]] || die "No docker-zulip state at $up" 3
  grep -q "SETTING_EXTERNAL_HOST: \"$ZULIP_HOST\"" "$ov" || die "EXTERNAL_HOST in $ov is not $ZULIP_HOST; refusing." 3
  if grep -q 'CERTIFICATES: "manual"' "$ov"; then echo "Already using CERTIFICATES=manual."; verify; return; fi
  grep -q 'CERTIFICATES: "self-signed"' "$ov" || die "Unexpected CERTIFICATES value in $ov; refusing." 3
  if ! $apply; then
    echo "DRY RUN — would: issue CA/cert in $tls; install into volume; back up $ov;"
    echo "set CERTIFICATES: \"manual\"; recreate zulip (~1 min unavailability, volumes untouched); verify."
    return
  fi
  issue; install_cert
  local backup="$ov.bak-$(date +%Y%m%dT%H%M%S)"
  cp -p "$ov" "$backup"
  sed -i 's/CERTIFICATES: "self-signed"/CERTIFICATES: "manual"/' "$ov"
  dc config --quiet || { cp -p "$backup" "$ov"; die "Invalid compose configuration; restored $backup"; }
  echo "Backup: $backup"
  dc up -d --wait --wait-timeout 300 zulip
  verify
}

renew() {
  local apply=false; [[ "${1:-}" == "--apply" ]] && apply=true
  if cert_ok && [[ "$(served_fp)" == "$(openssl x509 -noout -fingerprint -sha256 -in "$tls/zulip.crt")" ]]; then
    echo "Certificate valid and served; nothing to renew."; return
  fi
  $apply || { echo "DRY RUN — would issue/install the certificate and restart zulip (~1 min)."; return; }
  issue; install_cert
  dc restart zulip; dc up -d --wait --wait-timeout 300 zulip
  verify
}

rollback() {
  local apply=false; [[ "${1:-}" == "--apply" ]] && apply=true
  local last; last=$(ls -1t "$ov".bak-* 2>/dev/null | head -1 || true)
  [[ -n "$last" ]] || die "No backup of $ov found" 3
  echo "Rollback restores $last:"; diff "$ov" "$last" | sed -E 's/(ADMINISTRATOR: ).*/\1<redacted>/' || true
  $apply || { echo "DRY RUN. Run with --apply to restore and recreate zulip (~1 min)."; return; }
  cp -p "$ov" "$ov.rolledback-$(date +%Y%m%dT%H%M%S)"
  cp -p "$last" "$ov"
  dc config --quiet
  dc up -d --wait --wait-timeout 300 zulip
  echo "Rolled back to $last. Clients must stop using ZULIP_CA_BUNDLE (strict TLS will fail again)."
}

case "${1:-}" in
  issue) issue ;;
  install) install_cert ;;
  migrate) shift; migrate "$@" ;;
  renew) shift; renew "$@" ;;
  rollback) shift; rollback "$@" ;;
  verify) verify ;;
  *) sed -n '2,25p' "$0"; exit 2 ;;
esac
