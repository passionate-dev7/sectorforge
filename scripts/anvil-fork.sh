#!/usr/bin/env bash
# anvil-fork.sh — Start/stop/status a BSC mainnet fork via anvil
# chmod +x anvil-fork.sh
set -euo pipefail

export PATH="$HOME/.foundry/bin:$PATH"

ENV_FILE="/Users/kamal/Desktop/BNB/build/.env"
PID_FILE="/tmp/anvil-bsc-fork.pid"
LOG_FILE="/tmp/anvil-bsc-fork.log"
FORK_PORT=8546
FORK_RPC="http://127.0.0.1:${FORK_PORT}"

# ---------------------------------------------------------------------------
# Load BSC_RPC_URL from .env
# ---------------------------------------------------------------------------
load_env() {
  if [[ ! -f "$ENV_FILE" ]]; then
    echo "[anvil-fork] ERROR: .env not found at $ENV_FILE" >&2
    exit 1
  fi
  # Try sourcing first; fall back to grep+awk for envs with export or comments
  BSC_RPC_URL="$(grep -E '^BSC_RPC_URL=' "$ENV_FILE" | head -1 | awk -F= '{print $2}' | tr -d '[:space:]"'"'")"
  if [[ -z "$BSC_RPC_URL" ]]; then
    echo "[anvil-fork] ERROR: BSC_RPC_URL not set in $ENV_FILE" >&2
    exit 1
  fi
  echo "[anvil-fork] Using BSC RPC: $BSC_RPC_URL"
}

# ---------------------------------------------------------------------------
# Wait until anvil RPC is alive (polls eth_chainId)
# ---------------------------------------------------------------------------
wait_for_rpc() {
  local deadline=$(( $(date +%s) + 10 ))
  echo "[anvil-fork] Waiting for RPC at $FORK_RPC ..."
  while [[ $(date +%s) -lt $deadline ]]; do
    local chain_id
    chain_id=$(curl -s -X POST "$FORK_RPC" \
      -H "Content-Type: application/json" \
      -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' \
      2>/dev/null | grep -o '"result":"0x[^"]*"' | head -1 || true)
    if [[ -n "$chain_id" ]]; then
      echo "[anvil-fork] RPC responding — $chain_id"
      return 0
    fi
    sleep 1
  done
  echo "[anvil-fork] ERROR: RPC did not respond within 10 seconds. Check $LOG_FILE" >&2
  return 1
}

# ---------------------------------------------------------------------------
# start
# ---------------------------------------------------------------------------
cmd_start() {
  load_env

  if [[ -f "$PID_FILE" ]]; then
    local old_pid
    old_pid="$(cat "$PID_FILE")"
    if kill -0 "$old_pid" 2>/dev/null; then
      echo "[anvil-fork] Already running (PID $old_pid). Use 'status' or 'stop' first."
      exit 0
    else
      echo "[anvil-fork] Stale PID file found ($old_pid), removing."
      rm -f "$PID_FILE"
    fi
  fi

  echo "[anvil-fork] Starting BSC mainnet fork on port $FORK_PORT ..."
  nohup anvil \
    --fork-url "$BSC_RPC_URL" \
    --chain-id 56 \
    --port "$FORK_PORT" \
    > "$LOG_FILE" 2>&1 &

  local pid=$!
  echo "$pid" > "$PID_FILE"
  echo "[anvil-fork] anvil PID: $pid (log: $LOG_FILE)"

  wait_for_rpc || {
    echo "[anvil-fork] Killing failed anvil process..." >&2
    kill -TERM "$pid" 2>/dev/null || true
    rm -f "$PID_FILE"
    exit 1
  }

  echo "[anvil-fork] Fork ready. RPC: $FORK_RPC"
}

# ---------------------------------------------------------------------------
# stop
# ---------------------------------------------------------------------------
cmd_stop() {
  if [[ ! -f "$PID_FILE" ]]; then
    echo "[anvil-fork] No PID file at $PID_FILE — fork not running (or started externally)."
    exit 0
  fi

  local pid
  pid="$(cat "$PID_FILE")"

  if kill -0 "$pid" 2>/dev/null; then
    echo "[anvil-fork] Stopping anvil (PID $pid) ..."
    kill -TERM "$pid"
    sleep 2
    if kill -0 "$pid" 2>/dev/null; then
      echo "[anvil-fork] Process still alive, sending SIGKILL ..."
      kill -KILL "$pid" 2>/dev/null || true
    fi
    echo "[anvil-fork] Stopped."
  else
    echo "[anvil-fork] Process $pid not found (already dead)."
  fi

  rm -f "$PID_FILE"
}

# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------
cmd_status() {
  local pid=""
  local proc_alive=false
  local rpc_alive=false

  if [[ -f "$PID_FILE" ]]; then
    pid="$(cat "$PID_FILE")"
    if kill -0 "$pid" 2>/dev/null; then
      proc_alive=true
    fi
  fi

  local chain_id_hex=""
  chain_id_hex=$(curl -s -X POST "$FORK_RPC" \
    -H "Content-Type: application/json" \
    -d '{"jsonrpc":"2.0","method":"eth_chainId","params":[],"id":1}' \
    2>/dev/null | grep -o '"result":"0x[^"]*"' | head -1 || true)

  if [[ -n "$chain_id_hex" ]]; then
    rpc_alive=true
  fi

  echo "=== anvil-fork status ==="
  if [[ -n "$pid" ]]; then
    echo "PID file : $PID_FILE ($pid)"
    echo "Process  : $($proc_alive && echo 'ALIVE' || echo 'DEAD')"
  else
    echo "PID file : not found"
    echo "Process  : UNKNOWN (no PID file)"
  fi

  if $rpc_alive; then
    # Decode hex chain id to decimal
    local chain_dec
    chain_dec=$(printf "%d" "$chain_id_hex" 2>/dev/null || echo "$chain_id_hex")
    echo "RPC      : RESPONDING at $FORK_RPC (chainId=$chain_dec)"
  else
    echo "RPC      : NOT RESPONDING at $FORK_RPC"
  fi
}

# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
COMMAND="${1:-}"
case "$COMMAND" in
  start)  cmd_start  ;;
  stop)   cmd_stop   ;;
  status) cmd_status ;;
  *)
    echo "Usage: $0 {start|stop|status}" >&2
    exit 1
    ;;
esac
