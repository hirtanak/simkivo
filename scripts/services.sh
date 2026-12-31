#!/bin/bash
# Start / stop the local simkivo services detached from the shell:
#   API on 127.0.0.1:8000, dashboard HTTPS :8443 (+ :8080 -> https) via apps/dashboard/server.mjs.
#   scripts/services.sh start | stop | restart [api]     (api: without the dashboard)
#   scripts/services.sh status
# Settings: env or local.env (SIMKIVO_OLLAMA_URL, SIMKIVO_LLM_MODEL, SIMKIVO_CLUSTERS, SIMKIVO_ALLOW).
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
VAR="$ROOT/var"
mkdir -p "$VAR"
# site settings (LAN addresses, allowed clients) live in local.env, which is not committed;
# see local.env.example
if [ -f "$ROOT/local.env" ]; then set -a; . "$ROOT/local.env"; set +a; fi
export SIMKIVO_CLUSTERS="${SIMKIVO_CLUSTERS:-$ROOT/examples/clusters.yaml}"
export SIMKIVO_DATA="$VAR"
export SIMKIVO_OLLAMA_URL="${SIMKIVO_OLLAMA_URL:-http://localhost:11434}"

pid_on() { lsof -nP -t -iTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -1; }

start_one() {  # name port dir command...
  local name=$1 port=$2 dir=$3; shift 3
  if [ -n "$(pid_on "$port")" ]; then echo "$name already running (:$port)"; return; fi
  # new session (setsid via perl, macOS has no setsid(1)): the service must not share a process
  # group with whatever started it, or stopping that terminal / tool stops the service too
  # SIGHUP is ignored here instead of with nohup(1): in a LaunchDaemon nohup exits with
  # "can't detach from console" and the service never starts
  # redirected as a whole, so that no waiting shell keeps the caller's output open (`start | tail`)
  (cd "$dir" && exec perl -MPOSIX -e '$SIG{HUP} = "IGNORE"; POSIX::setsid(); exec @ARGV or die "exec: $!"' "$@") \
     >> "$VAR/$name.log" 2>&1 < /dev/null &
  for _ in $(seq 1 30); do [ -n "$(pid_on "$port")" ] && break; sleep 1; done
  if [ -n "$(pid_on "$port")" ]; then echo "$name started (:$port, log var/$name.log)"
  else echo "$name FAILED to start - see var/$name.log" >&2; fi
}

check_env() {
  # started as installed: a plain `uv run` would sync first and bring back what was left out (Gmsh)
  uv run --no-sync python -c 'import simkivo_api' 2>/dev/null && return
  echo "Simkivo is not installed in $ROOT: run uv sync there (docs/SETUP.md, 6.1)" >&2
  exit 1
}

stop_one() {  # name port: stop the whole session (npm -> node) that serves the port
  local pid pgid; pid=$(pid_on "$2")
  if [ -z "$pid" ]; then echo "$1 not running"; return; fi
  pgid=$(ps -o pgid= -p "$pid" | tr -d ' ')
  if [ -n "$pgid" ] && [ "$pgid" != "$(ps -o pgid= -p $$ | tr -d ' ')" ]; then kill -- "-$pgid"; else kill "$pid"; fi
  for _ in $(seq 1 20); do [ -z "$(pid_on "$2")" ] && break; sleep 0.5; done
  echo "$1 stopped"
}

status() {
  # readiness: database and disk decide; clusters and LLM providers only degrade it
  body=$(curl -s -m 20 -w '\n%{http_code}' http://127.0.0.1:8000/api/readyz)
  code=${body##*$'\n'}
  state=$(printf '%s' "${body%$'\n'*}" | grep -o '"status": *"[a-z_]*"' | head -1 | cut -d'"' -f4)
  case "$code" in
    200) msg="up ($state)" ;;
    503) msg="NOT READY - see simkivo-api doctor" ;;
    *) msg="DOWN ($code)" ;;
  esac
  printf "%-10s %-22s %s\n" api "127.0.0.1:8000" "$msg"
  code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' --cacert "$VAR/tls/ca.crt" https://localhost:8443/api/health)
  printf "%-10s %-22s %s\n" dashboard "https://localhost:8443" "$([ "$code" = 200 ] && echo up || echo "DOWN ($code)")"
  lan=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null)
  [ -n "$lan" ] && echo "LAN: https://$lan:8443  (trust var/tls/ca.crt on the client)"
}

case "${1:-status}" in
  start)
    [ -n "$(pid_on 8000)" ] || check_env
    [ "${2:-}" = api ] || [ -f "$VAR/tls/server.crt" ] || "$ROOT/infra/web/gen-tls.sh" "$VAR/tls"
    start_one api 8000 "$ROOT" uv run --no-sync simkivo-api
    [ "${2:-}" = api ] && exit
    [ -d "$ROOT/apps/dashboard/.next" ] || (cd "$ROOT/apps/dashboard" && npm run build)
    start_one dashboard 8443 "$ROOT/apps/dashboard" npm start
    status ;;
  stop) [ "${2:-}" = api ] || stop_one dashboard 8443; stop_one api 8000 ;;
  restart) "$0" stop "${2:-}"; sleep 1; "$0" start "${2:-}" ;;
  status) status ;;
  *) echo "usage: $0 start|stop|restart [api] | status" >&2; exit 2 ;;
esac
