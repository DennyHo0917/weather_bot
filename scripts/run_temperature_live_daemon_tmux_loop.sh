#!/usr/bin/env bash
set -euo pipefail

readonly WORKDIR="/trade/newbot"
if [[ -x "$WORKDIR/.venv/bin/python" ]]; then
  readonly PYTHON_BIN="$WORKDIR/.venv/bin/python"
else
  readonly PYTHON_BIN="$(command -v python)"
fi

if [[ -z "${TMUX:-}" ]]; then
  echo "run_temperature_live_daemon_tmux_loop.sh must be started inside tmux" >&2
  exit 2
fi

readonly RESTART_DELAY_SECONDS="${TEMPERATURE_LIVE_DAEMON_RESTART_DELAY_SECONDS:-5}"
stop_requested=0
restart_count=0

handle_stop() {
  stop_requested=1
}

trap handle_stop INT TERM

cd "$WORKDIR"
export PYTHONUNBUFFERED=1

while true; do
  if [[ "$restart_count" -gt 0 ]]; then
    export TEMPERATURE_LIVE_DAEMON_RESUME=1
  else
    export TEMPERATURE_LIVE_DAEMON_RESUME=0
  fi
  if "$PYTHON_BIN" scripts/run_temperature_live_daemon.py; then
    exit_code=0
  else
    exit_code=$?
  fi
  timestamp="$(date -Is)"
  if [[ "$stop_requested" -eq 1 || "$exit_code" -eq 0 ]]; then
    echo "[$timestamp] temperature live daemon stopped cleanly; tmux wrapper exiting"
    exit 0
  fi
  echo "[$timestamp] temperature live daemon exited with code $exit_code; restarting in ${RESTART_DELAY_SECONDS}s"
  restart_count=$((restart_count + 1))
  sleep "$RESTART_DELAY_SECONDS"
done
