#!/usr/bin/env bash
set -euo pipefail

readonly SESSION_NAME="${POLYMARKET_USER_WATCH_TMUX_SESSION_NAME:-1}"
readonly WINDOW_NAME="${POLYMARKET_USER_WATCH_TMUX_WINDOW_NAME:-0}"
readonly WORKDIR="${POLYMARKET_USER_WATCH_TMUX_WORKDIR:-/trade/newbot}"
if [[ -n "${POLYMARKET_USER_WATCH_TMUX_BIN:-}" ]]; then
  readonly TMUX_BIN="$POLYMARKET_USER_WATCH_TMUX_BIN"
else
  readonly TMUX_BIN="/usr/bin/tmux"
fi
python_has_runtime_deps() {
  "$1" -c 'import httpx, pydantic, pydantic_settings' >/dev/null 2>&1
}

resolve_python_bin() {
  if [[ -n "${POLYMARKET_USER_WATCH_PYTHON_BIN:-}" ]]; then
    printf '%s\n' "$POLYMARKET_USER_WATCH_PYTHON_BIN"
    return 0
  fi

  local venv_python="$WORKDIR/.venv/bin/python"
  if [[ -x "$venv_python" ]] && python_has_runtime_deps "$venv_python"; then
    printf '%s\n' "$venv_python"
    return 0
  fi

  command -v python
}

readonly PYTHON_BIN="$(resolve_python_bin)"
printf -v START_CMD 'export PYTHONUNBUFFERED=1; %q scripts/run_polymarket_user_trade_watch.py' "$PYTHON_BIN"
readonly START_CMD

has_session() {
  "$TMUX_BIN" has-session -t "$SESSION_NAME" 2>/dev/null
}

configure_session() {
  "$TMUX_BIN" set-option -t "$SESSION_NAME" allow-rename off >/dev/null
  "$TMUX_BIN" set-hook -t "$SESSION_NAME" after-new-window 'rename-window "#{window_index}"' >/dev/null
}

configure_window() {
  "$TMUX_BIN" set-window-option -t "${SESSION_NAME}:${WINDOW_NAME}" automatic-rename on >/dev/null
  "$TMUX_BIN" set-window-option -t "${SESSION_NAME}:${WINDOW_NAME}" automatic-rename-format '#I' >/dev/null
  "$TMUX_BIN" rename-window -t "${SESSION_NAME}:${WINDOW_NAME}" "$WINDOW_NAME"
  "$TMUX_BIN" set-window-option -t "${SESSION_NAME}:${WINDOW_NAME}" remain-on-exit on >/dev/null
}

start_session() {
  if has_session; then
    echo "tmux session '$SESSION_NAME' already exists"
    return 0
  fi

  "$TMUX_BIN" new-session -d -s "$SESSION_NAME" -n "$WINDOW_NAME" -c "$WORKDIR"
  configure_session
  configure_window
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
  if ! has_session; then
    echo "tmux session '$SESSION_NAME' is not running"
    return 1
  fi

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
