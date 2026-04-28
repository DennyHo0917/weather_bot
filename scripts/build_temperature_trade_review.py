from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pm_path_arb.temperature.review import build_temperature_trade_review


def main() -> int:
    parser = argparse.ArgumentParser(description="Build temperature trade review artifacts.")
    parser.add_argument("--runtime-root", default=".runtime", help="runtime root containing temperature journals")
    parser.add_argument(
        "--output-dir",
        default=None,
        help="review output directory; defaults to <runtime-root>/temperature/review",
    )
    parser.add_argument(
        "--sell-win-price",
        default="0.99",
        help="SELL fill price at or above this threshold is treated as a win",
    )
    parser.add_argument(
        "--unresolved-policy",
        choices=["loss", "unknown"],
        default="loss",
        help="how to classify positions without win/loss evidence",
    )
    args = parser.parse_args()

    result = build_temperature_trade_review(
        runtime_root=args.runtime_root,
        output_dir=args.output_dir,
        sell_win_price=Decimal(args.sell_win_price),
        unresolved_policy=args.unresolved_policy,
    )
    print(
        "review built: "
        f"positions={result['position_count']} "
        f"events={result['lifecycle_event_count']} "
        f"mapped={result['mapped_position_count']} "
        f"unmapped={result['unmapped_position_count']} "
        f"cities={result['city_count']} "
        f"output_dir={result['output_dir']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
