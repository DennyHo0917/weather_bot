#!/usr/bin/env bash
set -euo pipefail

readonly SESSION_NAME="0"
readonly WINDOW_NAME="0"
readonly WORKDIR="/trade/newbot"
readonly TMUX_BIN="/usr/bin/tmux"
if [[ -x "$WORKDIR/.venv/bin/python" ]]; then
  readonly PYTHON_BIN="$WORKDIR/.venv/bin/python"
else
  readonly PYTHON_BIN="$(command -v python)"
fi
readonly START_CMD="export PYTHONUNBUFFERED=1; exec \"$PYTHON_BIN\" scripts/run_temperature_live_daemon.py"

has_session() {
  "$TMUX_BIN" has-session -t "$SESSION_NAME" 2>/dev/null
}

start_session() {
  if has_session; then
    echo "tmux session '$SESSION_NAME' already exists"
    return 0
  fi

  "$TMUX_BIN" new-session -d -s "$SESSION_NAME" -n "$WINDOW_NAME" -c "$WORKDIR"
  "$TMUX_BIN" set-option -t "$SESSION_NAME" allow-rename off >/dev/null
  "$TMUX_BIN" set-hook -t "$SESSION_NAME" after-new-window 'rename-window "#{window_index}"' >/dev/null
  "$TMUX_BIN" set-window-option -t "${SESSION_NAME}:${WINDOW_NAME}" automatic-rename on >/dev/null
  "$TMUX_BIN" set-window-option -t "${SESSION_NAME}:${WINDOW_NAME}" automatic-rename-format '#I' >/dev/null
  "$TMUX_BIN" rename-window -t "${SESSION_NAME}:${WINDOW_NAME}" "$WINDOW_NAME"
  "$TMUX_BIN" set-window-option -t "${SESSION_NAME}:${WINDOW_NAME}" remain-on-exit on >/dev/null
  "$TMUX_BIN" send-keys -t "${SESSION_NAME}:${WINDOW_NAME}" "$START_CMD" C-m
}

stop_session() {
  if ! has_session; then
    echo "tmux session '$SESSION_NAME' is not running"
    return 0
  fi

  "$TMUX_BIN" kill-session -t "$SESSION_NAME"
}

status_session() {
  if ! has_session; then
    echo "tmux session '$SESSION_NAME' is not running"
    return 1
  fi

  "$TMUX_BIN" list-panes -t "${SESSION_NAME}:${WINDOW_NAME}" \
    -F "session=#{session_name} window=#{window_name} pane_pid=#{pane_pid} dead=#{pane_dead} cmd=#{pane_current_command}"
}

attach_session() {
  exec "$TMUX_BIN" attach -t "$SESSION_NAME"
}

restart_session() {
  stop_session
  start_session
}

usage() {
  echo "usage: $0 {start|stop|restart|status|attach}" >&2
}

case "${1:-start}" in
  start)
    start_session
    ;;
  stop)
    stop_session
    ;;
  restart)
    restart_session
    ;;
  status)
    status_session
    ;;
  attach)
    attach_session
    ;;
  *)
    usage
    exit 2
    ;;
esac
