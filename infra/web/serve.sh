#!/bin/sh
# Start / stop the dashboard for LAN access.
#   infra/web/serve.sh start|stop|restart|status
# API:  http://127.0.0.1:8000 (localhost only)
# Web:  https://<this-mac>:8443  (+ http :8080 redirect), LAN only, login required
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
VAR="$ROOT/var"
mkdir -p "$VAR"
if [ -f "$ROOT/local.env" ]; then set -a; . "$ROOT/local.env"; set +a; fi  # site settings, not committed
: "${SIMKIVO_CLUSTERS:=$ROOT/examples/clusters.yaml}"
: "${SIMKIVO_OLLAMA_URL:=http://localhost:11434}"
export SIMKIVO_CLUSTERS SIMKIVO_OLLAMA_URL SIMKIVO_DATA="$VAR"

running() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

start() {
  [ -f "$VAR/tls/server.crt" ] || "$ROOT/infra/web/gen-tls.sh" "$VAR/tls"
  if running "$VAR/api.pid"; then echo "api already running"; else
    (cd "$ROOT" && nohup uv run --no-sync simkivo-api >> "$VAR/api.log" 2>&1 & echo $! > "$VAR/api.pid")
    echo "api started (log $VAR/api.log)"
  fi
  if running "$VAR/web.pid"; then echo "web already running"; else
    [ -d "$ROOT/apps/dashboard/.next" ] || (cd "$ROOT/apps/dashboard" && npm run build)
    (cd "$ROOT/apps/dashboard" && SIMKIVO_TLS_DIR="$VAR/tls" NODE_ENV=production \
      nohup node server.mjs >> "$VAR/web.log" 2>&1 & echo $! > "$VAR/web.pid")
    echo "web started (log $VAR/web.log)"
  fi
}

stop() {
  for s in web api; do
    if running "$VAR/$s.pid"; then
      pid=$(cat "$VAR/$s.pid")
      pkill -TERM -P "$pid" 2>/dev/null || true   # uv / node children
      kill "$pid" 2>/dev/null || true
      echo "$s stopped"
    fi
    rm -f "$VAR/$s.pid"
  done
}

status() {
  for s in api web; do
    if running "$VAR/$s.pid"; then echo "$s: running (pid $(cat "$VAR/$s.pid"))"; else echo "$s: stopped"; fi
  done
  lsof -nP -iTCP -sTCP:LISTEN 2>/dev/null | awk '/:8000|:8443|:8080/ {print "  listening", $9}'
}

case "${1:-status}" in
  start) start ;;
  stop) stop ;;
  restart) stop; sleep 1; start ;;
  status) status ;;
  *) echo "usage: $0 start|stop|restart|status" >&2; exit 2 ;;
esac
