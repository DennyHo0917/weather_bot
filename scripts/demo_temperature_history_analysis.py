from __future__ import annotations

import argparse
import json
from pathlib import Path

import pyarrow.parquet as pq


def _load_rows(path: Path) -> list[dict]:
    table = pq.read_table(path)
    return table.to_pylist()


def main() -> None:
    parser = argparse.ArgumentParser(description="Demo analysis for historical weather backfill output.")
    parser.add_argument("--dataset-dir", required=True, help="Backfill output directory")
    parser.add_argument("--station-id", required=True, help="Station id / ICAO to inspect")
    parser.add_argument("--local-date", required=True, help="Local date in YYYY-MM-DD")
    args = parser.parse_args()

    dataset_dir = Path(args.dataset_dir)
    observations = _load_rows(dataset_dir / "observations_raw.parquet")
    observation_summary = _load_rows(dataset_dir / "observations_daily_summary.parquet")
    forecasts = _load_rows(dataset_dir / "forecasts_raw.parquet")

    station_observations = [
        row
        for row in observations
        if row["station_id"] == args.station_id and row["obs_time_local"].startswith(args.local_date)
    ]
    station_forecasts = [
        row
        for row in forecasts
        if row["station_id"] == args.station_id
        and row["record_type"] == "hourly_forecast"
        and str(row["target_time_local"]).startswith(args.local_date)
    ]
    daily_summary = next(
        (
            row
            for row in observation_summary
            if row["station_id"] == args.station_id and str(row["local_date"]) == args.local_date
        ),
        None,
    )

    print(f"station={args.station_id} local_date={args.local_date}")
    print(f"forecast_points={len(station_forecasts)} observation_points={len(station_observations)}")
    if daily_summary is not None:
        print(f"daily_max_temp_c={daily_summary['daily_max_temp_c']}")
        print(f"first_time_reach_temp_c={daily_summary['first_time_reach_temp_c']}")
    forecast_high = max(
        (row["temperature_2m_c"] for row in station_forecasts if row["temperature_2m_c"] is not None),
        default=None,
    )
    print(f"forecast_daily_high_c={forecast_high}")
    print("sample_forecast_vs_obs:")
    for forecast_row, observation_row in zip(station_forecasts[:5], station_observations[:5], strict=False):
        print(
            json.dumps(
                {
                    "forecast_local": forecast_row.get("target_time_local"),
                    "forecast_temp_c": forecast_row.get("temperature_2m_c"),
                    "obs_local": None if observation_row is None else observation_row.get("obs_time_local"),
                    "obs_temp_c": None if observation_row is None else observation_row.get("temperature_c"),
                },
                ensure_ascii=True,
            )
        )


if __name__ == "__main__":
    main()
