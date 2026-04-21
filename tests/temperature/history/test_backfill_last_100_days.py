import json
from datetime import UTC, date, datetime, timedelta

import pyarrow.parquet as pq

from pm_path_arb.temperature.history.jobs.backfill_last_100_days import HistoryBackfillJob
from pm_path_arb.temperature.history.models.schema import ForecastRawRecord, ObservationRawRecord


class _FakeService:
    def fetch_observations(self, request):
        rows = []
        current = request.start_date
        while current <= request.end_date:
            base = datetime(current.year, current.month, current.day, 18, 0, tzinfo=UTC)
            rows.append(
                ObservationRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source="iem_metar",
                    obs_time_utc=base,
                    obs_time_local=base.isoformat(),
                    temperature_c=20.0,
                    dewpoint_c=10.0,
                    wind_speed_mps=2.0,
                    wind_dir_deg=180,
                    cloud_cover_text="SCT",
                    raw_text=f"METAR {request.station.station_id}",
                    raw_json="{}",
                    source_priority=1,
                )
            )
            current += timedelta(days=1)
        return rows

    def fetch_forecasts(self, request):
        rows = []
        current = request.start_date
        while current <= request.end_date:
            base = datetime(current.year, current.month, current.day, 9, 0, tzinfo=UTC)
            rows.append(
                ForecastRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source="openmeteo_historical_forecast",
                    record_type="hourly_forecast",
                    target_time_utc=base,
                    target_time_local=base.isoformat(),
                    temperature_2m_c=18.0,
                    dewpoint_2m_c=8.0,
                    cloud_cover_pct=25.0,
                    wind_speed_10m=2.5,
                    source_model="best_match",
                    raw_json="{}",
                    source_priority=1,
                )
            )
            rows.append(
                ForecastRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source="iem_taf",
                    record_type="taf",
                    issue_time_utc=base,
                    valid_from_utc=base,
                    valid_to_utc=base + timedelta(hours=12),
                    raw_taf=f"TAF {request.station.station_id}",
                    parsed_taf_json="[]",
                    raw_json="{}",
                    source_priority=2,
                )
            )
            current += timedelta(days=1)
        return rows


def test_history_backfill_job_exports_strategy_station_outputs(tmp_path, monkeypatch) -> None:
    markets_path = tmp_path / "markets.json"
    markets_path.write_text(
        json.dumps(
            [
                {
                    "city": "Chicago",
                    "station_name": "Chicago O'Hare Intl Airport",
                    "icao": "KORD",
                    "lat": 41.9742,
                    "lon": -87.9073,
                    "timezone": "America/Chicago",
                    "target_date": "2026-04-21",
                },
                {
                    "city": "Toronto",
                    "station_name": "Toronto Pearson Intl Airport",
                    "icao": "CYYZ",
                    "lat": 43.6777,
                    "lon": -79.6248,
                    "timezone": "America/Toronto",
                    "target_date": "2026-04-21",
                },
                {
                    "city": "Beijing",
                    "station_name": "Beijing Capital International Airport",
                    "icao": "ZBAA",
                    "lat": 40.0799,
                    "lon": 116.6031,
                    "timezone": "Asia/Shanghai",
                    "target_date": "2026-04-21",
                },
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(HistoryBackfillJob, "_build_service", lambda self, cache_dir: _FakeService())
    job = HistoryBackfillJob()
    outputs = job.run(markets_path=markets_path, output_dir=tmp_path / "dataset", history_days=2, max_workers=2)

    assert outputs["observations_raw"].exists()
    assert outputs["forecasts_raw"].exists()
    assert outputs["manifest"].exists()

    manifest = json.loads(outputs["manifest"].read_text(encoding="utf-8"))
    assert sorted(manifest["obs_completed_station_ids"]) == ["CYYZ", "KORD", "ZBAA"]
    assert sorted(manifest["forecast_completed_station_ids"]) == ["CYYZ", "KORD", "ZBAA"]

    observation_rows = pq.read_table(outputs["observations_daily_summary"]).to_pylist()
    forecast_rows = pq.read_table(outputs["forecasts_daily_summary"]).to_pylist()
    assert len(observation_rows) == 6
    assert len(forecast_rows) == 6

    rerun_outputs = job.run(markets_path=markets_path, output_dir=tmp_path / "dataset", history_days=2, max_workers=2)
    assert rerun_outputs["observations_raw"] == outputs["observations_raw"]
