#!/bin/sh
# Copyright (c) 2026 Nishant Singh
# SPDX-License-Identifier: MIT
#
# GreenSight IT - install what is missing, then start the chosen part (macOS and Linux).
# Normally started by:
#   sh simulator/run_demo_mac_linux.sh [--share]             TEST: server + simulator + agent on this computer
#   sh pilot/server/start_server_mac_linux.sh [--share|--lan] REAL PILOT: server + dashboard
#   sh pilot/client/start_agent_mac_linux.sh --server=URL --token=KEY   REAL PILOT: agent on a monitored computer
# Options: --mode=demo|server|agent  --share  --lan  --no-agent  --port=N  --server=URL  --token=KEY  --ca=FILE
# Installs only uv (in your home folder; it provides Python 3.12, psutil and cryptography) and,
# with --share, cloudflared via Homebrew if available. Ctrl+C stops everything. Works from any folder.
set -u
MODE=demo; PORT=""; SHARE=0; LAN=0; AGENT=1; SERVER=""; TOKEN=""; CA=""
for a in "$@"; do
  case "$a" in
    --mode=*) MODE="${a#--mode=}" ;;
    --share) SHARE=1 ;;
    --lan) LAN=1 ;;
    --no-agent) AGENT=0 ;;
    --port=*) PORT="${a#--port=}" ;;
    --server=*) SERVER="${a#--server=}" ;;
    --token=*) TOKEN="${a#--token=}" ;;
    --ca=*) CA="${a#--ca=}" ;;
    *) echo "Unknown option: $a"; exit 2 ;;
  esac
done
case "$MODE" in demo|server|agent) ;; *) echo "--mode must be demo, server or agent"; exit 2 ;; esac
[ "$SHARE" = 1 ] && [ "$LAN" = 1 ] && { echo "Choose either --share or --lan, not both."; exit 2; }

# Find the project folder: walk up from this script and from the current folder.
ROOT=""
for start in "$(cd "$(dirname "$0")" 2>/dev/null && pwd)" "$PWD"; do
  d="$start"
  for _ in 1 2 3 4; do
    if [ -f "$d/launch.py" ] && [ -f "$d/server/server.py" ]; then ROOT="$d"; break 2; fi
    d="$(dirname "$d")"
  done
done
[ -n "$ROOT" ] || { echo "Could not find launch.py. Run this from inside the GreenSight IT project folder."; exit 1; }
cd "$ROOT" || exit 1
RT="$ROOT/.runtime"
say() { printf '\n[%s] %s\n' "$1" "$2"; }
ok() { printf '    OK  %s\n' "$1"; }
warn() { printf '    !!  %s\n' "$1"; }
echo "GreenSight IT ($MODE) - folder: $ROOT"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"

say 1 "Checking uv (installs Python for GreenSight without touching any other Python)"
if ! command -v uv >/dev/null 2>&1; then
  echo "    Installing uv with the official installer (https://astral.sh/uv)..."
  if command -v curl >/dev/null 2>&1; then curl -LsSf https://astral.sh/uv/install.sh | sh
  else wget -qO- https://astral.sh/uv/install.sh | sh; fi
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi
command -v uv >/dev/null 2>&1 || { echo "uv could not be installed; see https://docs.astral.sh/uv/"; exit 1; }
ok "$(uv --version)"

say 2 "Python 3.12 and packages (psutil, cryptography)"
uv python install 3.12 || exit 1
PY="uv run --no-project --python 3.12 --with psutil --with cryptography python"
$PY -c "import sys, psutil, cryptography; print('    Python', sys.version.split()[0], '| psutil', psutil.__version__, '| cryptography', cryptography.__version__)" \
  || { echo "Packages could not be prepared (internet connection?)"; exit 1; }

# ---------------------------------------------------------------- agent: runs in this terminal
if [ "$MODE" = agent ]; then
  say 3 "Connecting this computer to a GreenSight server"
  if [ -z "$SERVER" ]; then
    if [ -f "$RT/credentials.json" ]; then SERVER="http://127.0.0.1:8765"
    else printf '    Server address (e.g. https://xyz.trycloudflare.com): '; read -r SERVER; fi
  fi
  [ -n "$SERVER" ] || { echo "A server address is needed."; exit 1; }
  case "$SERVER" in http://127.0.0.1*|http://localhost*) LOCAL=1 ;; *) LOCAL=0 ;; esac
  if [ -z "$TOKEN" ] && { [ "$LOCAL" = 0 ] || [ ! -f "$RT/credentials.json" ]; }; then
    printf '    WRITE key (GS_WRITE_TOKEN from the server): '; read -r TOKEN
    [ -n "$TOKEN" ] || { echo "The write key is needed."; exit 1; }
  fi
  set -- agent --server "$SERVER"
  [ -n "$TOKEN" ] && set -- "$@" --token "$TOKEN"
  [ -n "$CA" ] && set -- "$@" --ca "$CA"
  [ "$LOCAL" = 1 ] && set -- "$@" --fast
  ok "Starting the agent (read-only). Ctrl+C stops it."
  exec $PY "$ROOT/launch.py" "$@"
fi

# ---------------------------------------------------------------- demo / server
TUNNEL=""
if [ "$SHARE" = 1 ]; then
  say 3 "cloudflared (public HTTPS link and QR code)"
  if ! command -v cloudflared >/dev/null 2>&1 && command -v brew >/dev/null 2>&1; then brew install cloudflared; fi
  if command -v cloudflared >/dev/null 2>&1; then ok "cloudflared ready"; TUNNEL="--tunnel"
  else warn "cloudflared not installed (see https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/); continuing without a public link"; fi
fi
[ -n "$PORT" ] || { [ "$LAN" = 1 ] && PORT=8443 || PORT=8765; }
set -- "$MODE" --port "$PORT"
[ -n "$TUNNEL" ] && set -- "$@" --tunnel
[ "$LAN" = 1 ] && set -- "$@" --lan
[ "$MODE" = demo ] && [ "$AGENT" = 1 ] && set -- "$@" --with-agent

mkdir -p "$RT"; rm -f "$RT/launch_status.json"
say 4 "Starting GreenSight ($MODE) - log: $RT/launch.log"
$PY "$ROOT/launch.py" "$@" > "$RT/launch.log" 2>&1 &
PID=$!
trap 'kill "$PID" 2>/dev/null; echo; echo "GreenSight IT stopped."; exit 0' INT TERM
[ -n "$TUNNEL" ] && printf '    Creating the public link and QR code (can take 1-3 minutes)'
i=0
while [ ! -f "$RT/launch_status.json" ]; do
  kill -0 "$PID" 2>/dev/null || { echo; echo "GreenSight stopped during start-up:"; tail -20 "$RT/launch.log"; exit 1; }
  i=$((i+1)); [ $i -gt 240 ] && { echo; echo "Start-up is taking too long; see $RT/launch.log"; break; }
  [ $((i % 5)) -eq 0 ] && printf '.'
  sleep 2
done
echo
if grep -q '"state": "error"' "$RT/launch_status.json" 2>/dev/null; then
  echo "GreenSight could not start:"; tail -5 "$RT/launch.log"; exit 1
fi
ok "Running ($MODE). The dashboard opens in your browser."
if [ -n "$TUNNEL" ]; then
  if grep -q '"tunnel": "ok"' "$RT/launch_status.json" 2>/dev/null; then ok "Public link ready (see $RT/share_links.txt)"
  else warn "The public link could not be created (see $RT/launch.log). GreenSight runs on this computer only."; fi
fi
echo
echo "Keys: $RT/credentials.json (never share the write or admin key)."
[ "$MODE" = server ] && echo "Add real computers: sh pilot/client/start_agent_mac_linux.sh --server=<address> --token=<write key>"
echo "Dashboard link again: $PY launch.py dashboard"
echo "Press Ctrl+C to stop everything."
wait "$PID"
