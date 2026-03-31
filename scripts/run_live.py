from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.app.bootstrap import bootstrap
from pm_path_arb.app.live_manual import run_env_live_action
from pm_path_arb.common.errors import ConfigurationError


def main() -> int:
    print("warning: scripts/run_live.py currently targets the legacy weather runtime", file=sys.stderr)
    context = bootstrap(Path(__file__).resolve().parents[1] / "configs")
    payload = run_env_live_action(context)
    if context.env_settings.polymarket_live_output_json:
        output_path = Path(context.env_settings.polymarket_live_output_json)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(payload, indent=2, default=str),
            encoding="utf-8",
        )
    print(json.dumps(payload, indent=2, default=str))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
