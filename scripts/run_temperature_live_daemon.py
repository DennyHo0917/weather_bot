from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.app import bootstrap
from pm_path_arb.app.temperature_live_daemon import (
    build_env_temperature_live_daemon,
    daemon_report_json,
)
from pm_path_arb.common.errors import ConfigurationError

_FORCE_EXIT_CODE = 130


def _is_operator_stop_reason(reason: str | None) -> bool:
    if reason in {"manual_stop", "kill_switch_active"}:
        return True
    return bool(reason and reason.startswith("signal:"))


def _exit_code_from_report(report) -> int:
    if report.final_status != "STOPPED":
        return 2
    if _is_operator_stop_reason(report.stop_reason):
        return 0
    return 3


def _report_output(report) -> str:
    if _is_operator_stop_reason(report.stop_reason):
        return (
            "temperature live daemon stopped "
            f"status={report.final_status} reason={report.stop_reason}"
        )
    return daemon_report_json(report)


def main() -> int:
    if not os.environ.get("TMUX"):
        print("run_temperature_live_daemon.py must be started inside tmux", file=sys.stderr)
        return 2
    try:
        context = bootstrap(Path(__file__).resolve().parents[1] / "configs")
        daemon = build_env_temperature_live_daemon(context)
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    signal_count = 0

    def _handle_signal(signum, _frame) -> None:
        nonlocal signal_count
        signal_count += 1
        if signal_count > 1:
            print(f"received signal:{signum}; force exiting", file=sys.stderr, flush=True)
            os._exit(_FORCE_EXIT_CODE)
        print(
            f"received signal:{signum}; stopping gracefully, repeat Ctrl+C to force exit",
            file=sys.stderr,
            flush=True,
        )
        daemon.request_stop(f"signal:{signum}")

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    report = daemon.run(max_cycles=context.env_settings.polymarket_automation_max_cycles)
    print(_report_output(report))
    return _exit_code_from_report(report)


if __name__ == "__main__":
    raise SystemExit(main())
