from __future__ import annotations

import argparse

from pm_path_arb.temperature.history.live_station_export import (
    recover_station_csvs_from_checkpoints,
    run_live_station_history_export,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export 100-day station history CSVs for the current filtered live temperature markets."
    )
    parser.add_argument(
        "--runtime-state",
        default=".runtime/temperature/state/live_maintenance_state.json",
        help="Path to live_maintenance_state.json",
    )
    parser.add_argument(
        "--output-dir",
        default="data",
        help="Directory for station CSVs and intermediate parquet outputs",
    )
    parser.add_argument("--history-days", type=int, default=30, help="Number of days to backfill")
    parser.add_argument("--manual-overrides", help="Optional JSON/CSV station override file")
    parser.add_argument("--max-workers", type=int, default=2, help="Concurrent worker count")
    parser.add_argument("--source-model", action="append", dest="source_models", help="Open-Meteo source model")
    parser.add_argument(
        "--recover-only",
        action="store_true",
        help="Skip network backfill and rebuild station CSVs only from existing checkpoints",
    )
    args = parser.parse_args()

    if args.recover_only:
        csv_paths = recover_station_csvs_from_checkpoints(
            dataset_dir=f"{args.output_dir}/_history_dataset",
            output_dir=args.output_dir,
        )
        print(f"dataset_dir: {args.output_dir}/_history_dataset")
        for csv_path in csv_paths:
            print(f"csv: {csv_path}")
        return

    outputs = run_live_station_history_export(
        runtime_state_path=args.runtime_state,
        output_dir=args.output_dir,
        history_days=args.history_days,
        manual_overrides_path=args.manual_overrides,
        max_workers=args.max_workers,
        source_models=tuple(args.source_models or ["best_match"]),
    )
    print(f"markets: {outputs['markets']}")
    print(f"dataset_dir: {outputs['dataset_dir']}")
    for csv_path in outputs["csv_paths"]:
        print(f"csv: {csv_path}")


if __name__ == "__main__":
    main()
