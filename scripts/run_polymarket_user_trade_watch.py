from __future__ import annotations

import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.app.polymarket_user_trade_watch import build_env_polymarket_user_trade_watch
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.infra.logging.setup import configure_logging


def main() -> int:
    try:
        env_settings = EnvSettings()
        logger = configure_logging(
            level=env_settings.app_log_level,
            stdout=env_settings.app_log_stdout,
            log_file=env_settings.app_log_file,
            error_log_file=env_settings.app_error_log_file,
            max_bytes=env_settings.app_log_max_bytes,
            backup_count=env_settings.app_log_backup_count,
        )
        watcher = build_env_polymarket_user_trade_watch(env_settings, logger=logger)
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    def _handle_signal(signum, _frame) -> None:
        watcher.request_stop(f"signal:{signum}")

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    watcher.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
