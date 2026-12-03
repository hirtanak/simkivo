#!/bin/sh
# Local CA + server certificate for the dashboard's HTTPS server (LAN use).
#   infra/web/gen-tls.sh [OUT_DIR]          default: var/tls
# Install ca.crt (NOT ca.key) on each client PC once; re-run to renew the server cert
# (the CA is kept). Server certs last 397 days (Apple's limit for trusted TLS certs).
set -eu
OUT=${1:-var/tls}
HOST=$(scutil --get LocalHostName 2>/dev/null || hostname -s)
# IPv4 addresses of this machine (macOS: ifconfig, Linux: ip); re-run after an address change
IPS=$( (ifconfig 2>/dev/null || ip -4 addr 2>/dev/null) |
      awk '/inet / && $2 !~ /^127\./ {sub(/\/.*/, "", $2); print $2}')
mkdir -p "$OUT"
umask 077

if [ ! -f "$OUT/ca.key" ]; then
  openssl ecparam -name prime256v1 -genkey -noout -out "$OUT/ca.key"
  openssl req -x509 -new -key "$OUT/ca.key" -sha256 -days 3650 \
    -subj "/CN=Simkivo local CA ($HOST)" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "$OUT/ca.crt"
  echo "created CA $OUT/ca.crt"
fi

SAN="DNS:$HOST.local,DNS:$HOST,DNS:localhost,IP:127.0.0.1"
for ip in $IPS; do SAN="$SAN,IP:$ip"; done

openssl ecparam -name prime256v1 -genkey -noout -out "$OUT/server.key"
openssl req -new -key "$OUT/server.key" -subj "/CN=$HOST.local" -out "$OUT/server.csr"
cat > "$OUT/server.ext" <<EXT
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=$SAN
EXT
openssl x509 -req -in "$OUT/server.csr" -CA "$OUT/ca.crt" -CAkey "$OUT/ca.key" -CAcreateserial \
  -days 397 -sha256 -extfile "$OUT/server.ext" -out "$OUT/server.crt"
rm -f "$OUT/server.csr" "$OUT/server.ext"
chmod 644 "$OUT/ca.crt" "$OUT/server.crt"
echo "server certificate for: $SAN"
openssl x509 -in "$OUT/server.crt" -noout -enddate
