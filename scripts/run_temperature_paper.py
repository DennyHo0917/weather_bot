from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.app.bootstrap import bootstrap
from pm_path_arb.app.temperature_paper_manual import run_env_temperature_paper
from pm_path_arb.common.errors import ConfigurationError


def main() -> int:
    context = bootstrap(Path(__file__).resolve().parents[1] / "configs")
    payload = run_env_temperature_paper(context)
    print(json.dumps(payload, indent=2, default=str))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
