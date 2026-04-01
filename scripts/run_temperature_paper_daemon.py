from __future__ import annotations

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


def main() -> int:
    try:
        context = bootstrap(Path(__file__).resolve().parents[1] / "configs")
        daemon = build_env_temperature_paper_daemon(context)
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    def _handle_signal(signum, _frame) -> None:
        daemon.request_stop(f"signal:{signum}")

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    report = daemon.run(max_cycles=context.env_settings.polymarket_automation_max_cycles)
    print(daemon_report_json(report))
    return 0 if report.final_status == "STOPPED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
