import csv
import json
from datetime import UTC, datetime, timedelta

from pm_path_arb.temperature.history.jobs.backfill_last_100_days import HistoryBackfillJob
from pm_path_arb.temperature.history.live_station_export import (
    backfill_station_history_date_range,
    load_live_cycle_markets,
    recover_station_csvs_from_checkpoints,
    run_live_station_history_export,
)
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
            current += timedelta(days=1)
        return rows


def test_load_live_cycle_markets_reads_current_runtime_shape(tmp_path) -> None:
    runtime_state = tmp_path / "live_maintenance_state.json"
    runtime_state.write_text(
        json.dumps(
            {
                "cycle_inputs": [
                    {
                        "event": {
                            "city_key": "Chicago",
                            "display_name": "Chicago",
                            "timezone": "America/Chicago",
                            "target_date": "2026-04-21",
                            "resolution_source": {
                                "source_name": "wunderground.com",
                                "station_id": "KORD",
                                "station_name": "Chicago Airport",
                                "url": "https://example.test/history/KORD",
                            },
                        },
                        "city_profile": {
                            "display_name": "Chicago",
                            "latitude": 41.88,
                            "longitude": -87.63,
                            "country": "US",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    markets = load_live_cycle_markets(runtime_state)

    assert len(markets) == 1
    assert markets[0].city == "Chicago"
    assert markets[0].station_name == "Chicago Airport"
    assert markets[0].icao == "KORD"
    assert markets[0].lat == 41.88
    assert markets[0].lon == -87.63


def test_run_live_station_history_export_writes_station_csvs(tmp_path, monkeypatch) -> None:
    runtime_state = tmp_path / "live_maintenance_state.json"
    runtime_state.write_text(
        json.dumps(
            {
                "cycle_inputs": [
                    {
                        "event": {
                            "city_key": "Chicago",
                            "display_name": "Chicago",
                            "timezone": "America/Chicago",
                            "target_date": "2026-04-21",
                            "resolution_source": {
                                "source_name": "wunderground.com",
                                "station_id": "KORD",
                                "station_name": "Chicago Airport",
                                "url": "https://example.test/history/KORD",
                            },
                        },
                        "city_profile": {
                            "display_name": "Chicago",
                            "latitude": 41.88,
                            "longitude": -87.63,
                            "country": "US",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(HistoryBackfillJob, "_build_service", lambda self, cache_dir: _FakeService())

    outputs = run_live_station_history_export(
        runtime_state_path=runtime_state,
        output_dir=tmp_path / "data",
        history_days=2,
        max_workers=2,
    )

    markets_payload = json.loads((tmp_path / "data" / "markets.json").read_text(encoding="utf-8"))
    assert len(markets_payload["markets"]) == 1

    csv_paths = outputs["csv_paths"]
    assert len(csv_paths) == 1
    assert csv_paths[0].name == "Chicago Airport_Chicago.csv"

    with csv_paths[0].open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert rows
    assert set(rows[0].keys()) == {
        "local_time",
        "daily_forecast_high_c",
        "hourly_forecast_temp_c",
        "hourly_observed_temp_c",
    }
    assert any(row["daily_forecast_high_c"] == "18.0" for row in rows)
    assert any(row["hourly_forecast_temp_c"] == "18.0" for row in rows)
    assert any(row["hourly_observed_temp_c"] == "20.0" for row in rows)


def test_run_live_station_history_export_reuses_existing_markets_snapshot(tmp_path, monkeypatch) -> None:
    runtime_state = tmp_path / "live_maintenance_state.json"
    runtime_state.write_text(json.dumps({"cycle_inputs": []}), encoding="utf-8")

    output_dir = tmp_path / "data"
    output_dir.mkdir()
    (output_dir / "markets.json").write_text(
        json.dumps(
            {
                "markets": [
                    {
                        "city": "Chicago",
                        "station_name": "Chicago Airport",
                        "icao": "KORD",
                        "lat": 41.88,
                        "lon": -87.63,
                        "timezone": "America/Chicago",
                        "target_date": "2026-04-21",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(HistoryBackfillJob, "_build_service", lambda self, cache_dir: _FakeService())

    outputs = run_live_station_history_export(
        runtime_state_path=runtime_state,
        output_dir=output_dir,
        history_days=2,
        max_workers=2,
    )

    assert len(outputs["csv_paths"]) == 1
    assert outputs["csv_paths"][0].name == "Chicago Airport_Chicago.csv"


def test_recover_station_csvs_from_checkpoints_rebuilds_csvs(tmp_path, monkeypatch) -> None:
    runtime_state = tmp_path / "live_maintenance_state.json"
    runtime_state.write_text(
        json.dumps(
            {
                "cycle_inputs": [
                    {
                        "event": {
                            "city_key": "Chicago",
                            "display_name": "Chicago",
                            "timezone": "America/Chicago",
                            "target_date": "2026-04-21",
                            "resolution_source": {
                                "source_name": "wunderground.com",
                                "station_id": "KORD",
                                "station_name": "Chicago Airport",
                                "url": "https://example.test/history/KORD",
                            },
                        },
                        "city_profile": {
                            "display_name": "Chicago",
                            "latitude": 41.88,
                            "longitude": -87.63,
                            "country": "US",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(HistoryBackfillJob, "_build_service", lambda self, cache_dir: _FakeService())
    run_live_station_history_export(
        runtime_state_path=runtime_state,
        output_dir=tmp_path / "data",
        history_days=2,
        max_workers=2,
    )

    recovered = recover_station_csvs_from_checkpoints(
        dataset_dir=tmp_path / "data" / "_history_dataset",
        output_dir=tmp_path / "recovered",
        markets=load_live_cycle_markets(runtime_state),
    )

    assert len(recovered) == 1
    with recovered[0].open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows
    assert any(row["hourly_forecast_temp_c"] == "18.0" for row in rows)


def test_backfill_station_history_date_range_merges_existing_checkpoints(tmp_path, monkeypatch) -> None:
    runtime_state = tmp_path / "live_maintenance_state.json"
    runtime_state.write_text(
        json.dumps(
            {
                "cycle_inputs": [
                    {
                        "event": {
                            "city_key": "Chicago",
                            "display_name": "Chicago",
                            "timezone": "America/Chicago",
                            "target_date": "2026-04-21",
                            "resolution_source": {
                                "source_name": "wunderground.com",
                                "station_id": "KORD",
                                "station_name": "Chicago Airport",
                                "url": "https://example.test/history/KORD",
                            },
                        },
                        "city_profile": {
                            "display_name": "Chicago",
                            "latitude": 41.88,
                            "longitude": -87.63,
                            "country": "US",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(HistoryBackfillJob, "_build_service", lambda self, cache_dir: _FakeService())

    first = backfill_station_history_date_range(
        output_dir=tmp_path / "data",
        runtime_state_path=runtime_state,
        start_date=datetime(2026, 4, 20).date(),
        end_date=datetime(2026, 4, 21).date(),
        dataset_dir_name="_history_dataset_range",
    )
    second = backfill_station_history_date_range(
        output_dir=tmp_path / "data",
        runtime_state_path=runtime_state,
        start_date=datetime(2026, 4, 19).date(),
        end_date=datetime(2026, 4, 21).date(),
        dataset_dir_name="_history_dataset_range",
    )

    checkpoint_path = first["dataset_dir"] / ".checkpoints" / "observations" / "KORD.json"
    checkpoint_rows = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert len(checkpoint_rows) == 3

    with second["csv_paths"][0].open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert rows[0]["local_time"].startswith("2026-04-19")
    assert rows[-1]["local_time"].startswith("2026-04-21")
