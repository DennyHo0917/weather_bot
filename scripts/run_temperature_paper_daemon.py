from __future__ import annotations

import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.app import bootstrap
from pm_path_arb.app.temperature_paper_daemon import (
    build_env_temperature_paper_daemon,
    daemon_report_json,
)
from pm_path_arb.common.errors import ConfigurationError

_FORCE_EXIT_CODE = 130


def _is_operator_stop_reason(reason: str | None) -> bool:
    if reason in {"manual_stop", "kill_switch_active"}:
        return True
    return bool(reason and reason.startswith("signal:"))


def _report_output(report) -> str:
    if _is_operator_stop_reason(report.stop_reason):
        return (
            "temperature paper daemon stopped "
            f"status={report.final_status} reason={report.stop_reason}"
        )
    return daemon_report_json(report)


def main() -> int:
    try:
        context = bootstrap(Path(__file__).resolve().parents[1] / "configs")
        daemon = build_env_temperature_paper_daemon(context)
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
    return 0 if report.final_status == "STOPPED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
