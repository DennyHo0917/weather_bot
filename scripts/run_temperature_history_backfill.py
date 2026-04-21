from __future__ import annotations

import argparse

from pm_path_arb.temperature.history.jobs.backfill_last_100_days import HistoryBackfillJob


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill historical weather forecasts and observations.")
    parser.add_argument("--markets", required=True, help="Path to markets.json")
    parser.add_argument("--output-dir", required=True, help="Output directory for parquet files")
    parser.add_argument("--history-days", type=int, default=100, help="Number of days to backfill per station")
    parser.add_argument("--manual-overrides", help="Optional JSON/CSV station override file")
    parser.add_argument("--max-workers", type=int, default=4, help="Concurrent worker count")
    parser.add_argument("--source-model", action="append", dest="source_models", help="Open-Meteo source model")
    args = parser.parse_args()

    job = HistoryBackfillJob()
    outputs = job.run(
        markets_path=args.markets,
        output_dir=args.output_dir,
        history_days=args.history_days,
        manual_overrides_path=args.manual_overrides,
        max_workers=args.max_workers,
        source_models=tuple(args.source_models or ["best_match"]),
    )
    for name, path in outputs.items():
        print(f"{name}: {path}")


if __name__ == "__main__":
    main()
