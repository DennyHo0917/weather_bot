from __future__ import annotations

import csv
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from pm_path_arb.temperature.history.exporter import HistoryDatasetExporter
from pm_path_arb.temperature.history.jobs.backfill_last_100_days import HistoryBackfillJob
from pm_path_arb.temperature.history.models.schema import (
    BackfillManifest,
    ForecastFetchRequest,
    HistoryMarketInput,
    ObservationFetchRequest,
    StationMappingRecord,
)
from pm_path_arb.temperature.history.utils.station_matcher import StationMatcher

_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]+')


def load_live_cycle_markets(runtime_state_path: str | Path) -> list[HistoryMarketInput]:
    payload = json.loads(Path(runtime_state_path).read_text(encoding="utf-8"))
    cycle_inputs = payload.get("cycle_inputs") or []
    markets: list[HistoryMarketInput] = []
    seen: set[tuple[str, str, str, str]] = set()

    for cycle_input in cycle_inputs:
        event = cycle_input.get("event") or {}
        city_profile = cycle_input.get("city_profile") or {}
        resolution_source = event.get("resolution_source") or {}
        station_name = str(resolution_source.get("station_name") or "").strip()
        station_id = str(resolution_source.get("station_id") or "").strip().upper()
        timezone = str(event.get("timezone") or resolution_source.get("timezone") or "").strip()
        target_date = str(event.get("target_date") or "").strip()
        city = str(event.get("display_name") or city_profile.get("display_name") or event.get("city_key") or "").strip()
        if not all((city, station_name, station_id, timezone, target_date)):
            continue

        dedupe_key = (city, target_date, station_name, station_id)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        notes = _build_notes(resolution_source)
        icao = station_id if len(station_id) == 4 else None
        iata = station_id if len(station_id) == 3 else None
        markets.append(
            HistoryMarketInput(
                city=city,
                station_name=station_name,
                icao=icao,
                iata=iata,
                lat=_float_or_none(city_profile.get("latitude") or resolution_source.get("latitude")),
                lon=_float_or_none(city_profile.get("longitude") or resolution_source.get("longitude")),
                timezone=timezone,
                target_date=target_date,
                country=str(city_profile.get("country") or city_profile.get("country_code") or "").strip() or None,
                notes=notes,
            )
        )
    return markets


def run_live_station_history_export(
    *,
    runtime_state_path: str | Path,
    output_dir: str | Path,
    history_days: int = 100,
    manual_overrides_path: str | Path | None = None,
    max_workers: int = 4,
    source_models: tuple[str, ...] = ("best_match",),
) -> dict[str, Path | list[Path]]:
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    markets = load_live_cycle_markets(runtime_state_path)
    markets_path = output_root / "markets.json"
    if not markets and markets_path.exists():
        markets = _load_markets_snapshot(markets_path)
    if not markets:
        raise ValueError(f"no live cycle markets found in {runtime_state_path}")
    markets_path.write_text(
        json.dumps({"markets": [market.model_dump(mode="json") for market in markets]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    dataset_dir = output_root / "_history_dataset"
    outputs = HistoryBackfillJob().run(
        markets_path=markets_path,
        output_dir=dataset_dir,
        history_days=history_days,
        manual_overrides_path=manual_overrides_path,
        max_workers=max_workers,
        source_models=source_models,
    )
    csv_paths = export_station_csvs(dataset_dir=dataset_dir, output_dir=output_root, markets=markets)
    return {
        "markets": markets_path,
        "dataset_dir": dataset_dir,
        "csv_paths": csv_paths,
        **outputs,
    }


def backfill_station_history_date_range(
    *,
    output_dir: str | Path,
    start_date: date,
    end_date: date,
    runtime_state_path: str | Path = ".runtime/temperature/state/live_maintenance_state.json",
    dataset_dir_name: str | None = None,
    manual_overrides_path: str | Path | None = None,
    max_workers: int = 1,
    source_models: tuple[str, ...] = ("best_match",),
    include_noaa_asos_5min: bool = False,
) -> dict[str, Path | list[Path]]:
    del max_workers
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    markets = load_live_cycle_markets(runtime_state_path)
    markets_path = output_root / "markets.json"
    if not markets and markets_path.exists():
        markets = _load_markets_snapshot(markets_path)
    if not markets:
        raise ValueError(f"no live cycle markets found in {runtime_state_path}")
    markets_path.write_text(
        json.dumps({"markets": [market.model_dump(mode="json") for market in markets]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    dataset_dir = output_root / (
        dataset_dir_name
        or f"_history_dataset_{start_date.isoformat().replace('-', '')}_{end_date.isoformat().replace('-', '')}"
    )
    dataset_dir.mkdir(parents=True, exist_ok=True)

    station_matcher = StationMatcher(manual_overrides_path=manual_overrides_path)
    station_mappings = _dedupe_station_mappings(station_matcher.match_markets(markets))
    HistoryDatasetExporter(dataset_dir).export_station_mapping(station_mappings)

    manifest_path = dataset_dir / "manifest.json"
    manifest = _load_or_init_manifest(
        manifest_path=manifest_path,
        start_date=start_date,
        end_date=end_date,
    )
    manifest.station_mapping_complete = True
    HistoryBackfillJob._persist_manifest(manifest_path, manifest)

    checkpoints_dir = dataset_dir / ".checkpoints"
    observations_dir = checkpoints_dir / "observations"
    forecasts_dir = checkpoints_dir / "forecasts"
    observations_dir.mkdir(parents=True, exist_ok=True)
    forecasts_dir.mkdir(parents=True, exist_ok=True)

    service = HistoryBackfillJob()._build_service(dataset_dir / ".cache")
    service._enable_noaa_asos_5min = include_noaa_asos_5min

    for station in station_mappings:
        observation_path = observations_dir / f"{station.station_id}.json"
        observation_rows = _compact_observation_rows(_load_checkpoint_rows(observation_path))
        for segment_start, segment_end in _missing_date_segments(
            observation_rows,
            start_date=start_date,
            end_date=end_date,
            time_fields=("obs_time_utc",),
        ):
            fetched = service.fetch_observations(
                ObservationFetchRequest(
                    station=station,
                    start_date=segment_start,
                    end_date=segment_end,
                )
            )
            observation_rows = _merge_observation_rows(
                observation_rows,
                _compact_observation_rows([row.model_dump(mode="json") for row in fetched]),
            )
            HistoryBackfillJob._persist_checkpoint(observation_path, observation_rows)
        if station.station_id not in manifest.obs_completed_station_ids:
            manifest.obs_completed_station_ids.append(station.station_id)
            HistoryBackfillJob._persist_manifest(manifest_path, manifest)

        forecast_path = forecasts_dir / f"{station.station_id}.json"
        forecast_rows = _compact_forecast_rows(_load_checkpoint_rows(forecast_path))
        for segment_start, segment_end in _missing_date_segments(
            forecast_rows,
            start_date=start_date,
            end_date=end_date,
            time_fields=("target_time_utc", "issue_time_utc", "valid_from_utc"),
        ):
            fetched = service.fetch_forecasts(
                ForecastFetchRequest(
                    station=station,
                    start_date=segment_start,
                    end_date=segment_end,
                    source_models=source_models,
                )
            )
            forecast_rows = _merge_forecast_rows(
                forecast_rows,
                _compact_forecast_rows([row.model_dump(mode="json") for row in fetched]),
            )
            HistoryBackfillJob._persist_checkpoint(forecast_path, forecast_rows)
        if station.station_id not in manifest.forecast_completed_station_ids:
            manifest.forecast_completed_station_ids.append(station.station_id)
            HistoryBackfillJob._persist_manifest(manifest_path, manifest)

    csv_paths = recover_station_csvs_from_checkpoints(
        dataset_dir=dataset_dir,
        output_dir=output_root,
        markets=markets,
        start_date=start_date,
        end_date=end_date,
    )
    return {
        "markets": markets_path,
        "dataset_dir": dataset_dir,
        "csv_paths": csv_paths,
        "manifest": manifest_path,
    }


def export_station_csvs(
    *,
    dataset_dir: str | Path,
    output_dir: str | Path,
    markets: list[HistoryMarketInput] | None = None,
) -> list[Path]:
    dataset_root = Path(dataset_dir)
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    station_rows = pq.read_table(dataset_root / "station_mapping.parquet").to_pylist()
    observation_rows = pq.read_table(dataset_root / "observations_hourly.parquet").to_pylist()
    forecast_rows = pq.read_table(dataset_root / "forecasts_raw.parquet").to_pylist()
    forecast_daily_rows = pq.read_table(dataset_root / "forecasts_daily_summary.parquet").to_pylist()

    station_meta_rows = _station_meta_rows(station_rows, markets)
    observations_by_station = _select_best_hourly_observations(observation_rows)
    forecasts_by_station = _select_best_hourly_forecasts(forecast_rows)
    forecast_high_by_station = _select_daily_forecast_highs(forecast_daily_rows)

    csv_paths: list[Path] = []
    written_files: set[str] = set()
    for station_meta in station_meta_rows:
        station_id = station_meta["station_id"]
        station_name = station_meta["station_name"]
        city_name = station_meta["city_name"]
        filename = f"{_safe_filename_component(station_name)}_{_safe_filename_component(city_name)}.csv"
        if filename in written_files:
            continue
        written_files.add(filename)
        csv_path = output_root / filename
        _write_station_csv(
            csv_path=csv_path,
            observation_values=observations_by_station.get(station_id, {}),
            forecast_values=forecasts_by_station.get(station_id, {}),
            forecast_daily_highs=forecast_high_by_station.get(station_id, {}),
        )
        csv_paths.append(csv_path)

    return sorted(csv_paths)


def recover_station_csvs_from_checkpoints(
    *,
    dataset_dir: str | Path,
    output_dir: str | Path,
    markets: list[HistoryMarketInput] | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[Path]:
    dataset_root = Path(dataset_dir)
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)

    if markets is None:
        markets_path = output_root / "markets.json"
        if markets_path.exists():
            markets = _load_markets_snapshot(markets_path)
        else:
            markets = []

    station_meta_rows = _station_meta_rows([], markets)
    csv_paths: list[Path] = []
    written_files: set[str] = set()
    for station_meta in station_meta_rows:
        station_id = station_meta["station_id"]
        station_name = station_meta["station_name"]
        city_name = station_meta["city_name"]
        filename = f"{_safe_filename_component(station_name)}_{_safe_filename_component(city_name)}.csv"
        if filename in written_files:
            continue
        written_files.add(filename)

        observation_path = dataset_root / ".checkpoints" / "observations" / f"{station_id}.json"
        forecast_path = dataset_root / ".checkpoints" / "forecasts" / f"{station_id}.json"
        observation_rows = _load_checkpoint_rows(observation_path)
        forecast_rows = _load_checkpoint_rows(forecast_path)
        csv_path = output_root / filename
        _write_station_csv(
            csv_path=csv_path,
            observation_values=_aggregate_hourly_observations_from_raw_rows(observation_rows),
            forecast_values=_select_hourly_forecasts_from_raw_rows(forecast_rows),
            forecast_daily_highs=_select_daily_forecast_highs_from_raw_rows(forecast_rows),
            start_date=start_date,
            end_date=end_date,
        )
        csv_paths.append(csv_path)

    return sorted(csv_paths)


def _build_notes(resolution_source: dict[str, Any]) -> str | None:
    notes = {
        "resolution_source": resolution_source.get("source_name"),
        "resolution_url": resolution_source.get("url"),
    }
    filtered = {key: value for key, value in notes.items() if value not in {None, ""}}
    if not filtered:
        return None
    return ", ".join(f"{key}={value}" for key, value in filtered.items())


def _float_or_none(value: Any) -> float | None:
    if value in {None, ""}:
        return None
    return float(value)


def _station_id_from_row(row: dict[str, Any]) -> str | None:
    icao = str(row.get("icao") or "").strip().upper()
    if icao:
        return icao
    iata = str(row.get("iata") or "").strip().upper()
    if iata:
        return iata
    station_name = str(row.get("settlement_station_name") or "").strip()
    return station_name or None


def _station_meta_rows(
    station_rows: list[dict[str, Any]],
    markets: list[HistoryMarketInput] | None,
) -> list[dict[str, str]]:
    if markets:
        rows = []
        for market in markets:
            rows.append(
                {
                    "station_id": market.icao or market.iata or market.station_name,
                    "station_name": market.station_name,
                    "city_name": market.city,
                }
            )
        return rows

    rows = []
    for row in station_rows:
        station_id = _station_id_from_row(row)
        if station_id is None:
            continue
        rows.append(
            {
                "station_id": station_id,
                "station_name": str(row.get("settlement_station_name") or station_id),
                "city_name": str(row.get("polymarket_city") or station_id),
            }
        )
    return rows


def _select_best_hourly_observations(rows: list[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    selected: dict[str, dict[str, tuple[int, float | None]]] = {}
    for row in rows:
        station_id = str(row.get("station_id") or "").strip()
        local_time = str(row.get("obs_hour_local") or "").strip()
        if not station_id or not local_time:
            continue
        existing = selected.setdefault(station_id, {}).get(local_time)
        candidate = (int(row.get("source_priority") or 999), _float_or_none(row.get("temperature_c_last")))
        if existing is None or candidate[0] < existing[0]:
            selected[station_id][local_time] = candidate
    return {
        station_id: {local_time: value for local_time, (_, value) in entries.items()}
        for station_id, entries in selected.items()
    }


def _select_best_hourly_forecasts(rows: list[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    selected: dict[str, dict[str, tuple[int, float | None]]] = {}
    for row in rows:
        if row.get("record_type") != "hourly_forecast":
            continue
        station_id = str(row.get("station_id") or "").strip()
        local_time = str(row.get("target_time_local") or "").strip()
        if not station_id or not local_time:
            continue
        existing = selected.setdefault(station_id, {}).get(local_time)
        candidate = (int(row.get("source_priority") or 999), _float_or_none(row.get("temperature_2m_c")))
        if existing is None or candidate[0] < existing[0]:
            selected[station_id][local_time] = candidate
    return {
        station_id: {local_time: value for local_time, (_, value) in entries.items()}
        for station_id, entries in selected.items()
    }


def _select_daily_forecast_highs(rows: list[dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    selected: dict[str, dict[str, tuple[int, float | None]]] = {}
    for row in rows:
        station_id = str(row.get("station_id") or "").strip()
        local_date = str(row.get("local_date") or "").strip()
        if not station_id or not local_date:
            continue
        existing = selected.setdefault(station_id, {}).get(local_date)
        candidate = (
            0 if row.get("qc_flag") == "ok" else 1,
            _float_or_none(row.get("latest_forecast_high_c")),
        )
        if existing is None or candidate[0] < existing[0]:
            selected[station_id][local_date] = candidate
    return {
        station_id: {local_date: value for local_date, (_, value) in entries.items()}
        for station_id, entries in selected.items()
    }


def _aggregate_hourly_observations_from_raw_rows(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    selected: dict[str, tuple[int, datetime, float | None]] = {}
    for row in rows:
        local_time = str(row.get("obs_time_local") or "").strip()
        utc_time = str(row.get("obs_time_utc") or "").strip()
        if not local_time or not utc_time:
            continue
        local_hour = _parse_local_time(local_time).replace(minute=0, second=0, microsecond=0).isoformat()
        candidate = (
            int(row.get("source_priority") or 999),
            datetime.fromisoformat(utc_time.replace("Z", "+00:00")),
            _float_or_none(row.get("temperature_c")),
        )
        existing = selected.get(local_hour)
        if existing is None or candidate[0] < existing[0] or (candidate[0] == existing[0] and candidate[1] > existing[1]):
            selected[local_hour] = candidate
    return {local_hour: value for local_hour, (_, _, value) in selected.items()}


def _select_hourly_forecasts_from_raw_rows(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    selected: dict[str, tuple[int, float | None]] = {}
    for row in rows:
        if row.get("record_type") != "hourly_forecast":
            continue
        local_time = str(row.get("target_time_local") or "").strip()
        if not local_time:
            continue
        candidate = (int(row.get("source_priority") or 999), _float_or_none(row.get("temperature_2m_c")))
        existing = selected.get(local_time)
        if existing is None or candidate[0] < existing[0]:
            selected[local_time] = candidate
    return {local_time: value for local_time, (_, value) in selected.items()}


def _select_daily_forecast_highs_from_raw_rows(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    selected: dict[str, float | None] = {}
    for local_time, temperature_c in _select_hourly_forecasts_from_raw_rows(rows).items():
        local_date = _parse_local_time(local_time).date().isoformat()
        current = selected.get(local_date)
        if current is None or (temperature_c is not None and temperature_c > current):
            selected[local_date] = temperature_c
    return selected


def _parse_local_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _safe_filename_component(value: str) -> str:
    cleaned = _INVALID_FILENAME_CHARS.sub("_", value.strip())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or "unknown"


def _load_markets_snapshot(path: Path) -> list[HistoryMarketInput]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("markets") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    return [HistoryMarketInput.model_validate(row) for row in rows]


def _load_checkpoint_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, list) else []


def _load_or_init_manifest(
    *,
    manifest_path: Path,
    start_date: date,
    end_date: date,
) -> BackfillManifest:
    if manifest_path.exists():
        manifest = BackfillManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = BackfillManifest(
            generated_at=datetime.now().astimezone(),
            history_days=(end_date - start_date).days + 1,
        )
    manifest.metadata["start_date"] = start_date.isoformat()
    manifest.metadata["end_date"] = end_date.isoformat()
    return manifest


def _dedupe_station_mappings(mappings: list[StationMappingRecord]) -> list[StationMappingRecord]:
    deduped: dict[str, StationMappingRecord] = {}
    for mapping in mappings:
        existing = deduped.get(mapping.station_id)
        if existing is None:
            deduped[mapping.station_id] = mapping
            continue
        merged_notes = ", ".join(value for value in (existing.notes, mapping.notes) if value) or None
        deduped[mapping.station_id] = existing.model_copy(update={"notes": merged_notes})
    return list(deduped.values())


def _missing_date_segments(
    rows: list[dict[str, Any]],
    *,
    start_date: date,
    end_date: date,
    time_fields: tuple[str, ...],
) -> list[tuple[date, date]]:
    if not rows:
        return [(start_date, end_date)]

    row_dates = [_extract_row_date(row, time_fields=time_fields) for row in rows]
    row_dates = [value for value in row_dates if value is not None]
    if not row_dates:
        return [(start_date, end_date)]

    covered_start = min(row_dates)
    covered_end = max(row_dates)
    segments: list[tuple[date, date]] = []
    if start_date < covered_start:
        segments.append((start_date, min(end_date, covered_start - timedelta(days=1))))
    if end_date > covered_end:
        segments.append((max(start_date, covered_end + timedelta(days=1)), end_date))
    return [segment for segment in segments if segment[0] <= segment[1]]


def _extract_row_date(row: dict[str, Any], *, time_fields: tuple[str, ...]) -> date | None:
    for field in time_fields:
        raw_value = row.get(field)
        if raw_value in {None, ""}:
            continue
        return datetime.fromisoformat(str(raw_value).replace("Z", "+00:00")).date()
    return None


def _merge_observation_rows(
    existing_rows: list[dict[str, Any]],
    new_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in existing_rows + new_rows:
        merged[_observation_row_key(row)] = row
    return sorted(
        merged.values(),
        key=lambda row: (
            str(row.get("obs_time_utc") or ""),
            str(row.get("source") or ""),
            str(row.get("raw_text") or ""),
        ),
    )


def _merge_forecast_rows(
    existing_rows: list[dict[str, Any]],
    new_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in existing_rows + new_rows:
        merged[_forecast_row_key(row)] = row
    return sorted(
        merged.values(),
        key=lambda row: (
            str(row.get("target_time_utc") or row.get("issue_time_utc") or row.get("valid_from_utc") or ""),
            str(row.get("source") or ""),
            str(row.get("record_type") or ""),
        ),
    )


def _observation_row_key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row.get("source"),
        row.get("obs_time_utc"),
        row.get("temperature_c"),
        row.get("source_priority"),
    )


def _forecast_row_key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row.get("record_type"),
        row.get("source"),
        row.get("target_time_utc"),
        row.get("issue_time_utc"),
        row.get("valid_from_utc"),
        row.get("source_model"),
        row.get("temperature_2m_c"),
        row.get("source_priority"),
    )


def _compact_observation_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    compacted = []
    for row in rows:
        compacted.append(
            {
                "station_id": row.get("station_id"),
                "icao": row.get("icao"),
                "source": row.get("source"),
                "obs_time_utc": row.get("obs_time_utc"),
                "obs_time_local": row.get("obs_time_local"),
                "temperature_c": row.get("temperature_c"),
                "source_priority": row.get("source_priority"),
            }
        )
    return compacted


def _compact_forecast_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    compacted = []
    for row in rows:
        compacted.append(
            {
                "station_id": row.get("station_id"),
                "icao": row.get("icao"),
                "source": row.get("source"),
                "record_type": row.get("record_type"),
                "target_time_utc": row.get("target_time_utc"),
                "target_time_local": row.get("target_time_local"),
                "temperature_2m_c": row.get("temperature_2m_c"),
                "source_model": row.get("source_model"),
                "issue_time_utc": row.get("issue_time_utc"),
                "valid_from_utc": row.get("valid_from_utc"),
                "source_priority": row.get("source_priority"),
            }
        )
    return compacted


def _write_station_csv(
    *,
    csv_path: Path,
    observation_values: dict[str, float | None],
    forecast_values: dict[str, float | None],
    forecast_daily_highs: dict[str, float | None],
    start_date: date | None = None,
    end_date: date | None = None,
) -> None:
    local_times = sorted(set(observation_values) | set(forecast_values), key=_parse_local_time)
    rows = []
    for local_time in local_times:
        local_date = _parse_local_time(local_time).date().isoformat()
        if start_date is not None and local_date < start_date.isoformat():
            continue
        if end_date is not None and local_date > end_date.isoformat():
            continue
        rows.append(
            {
                "local_time": local_time,
                "daily_forecast_high_c": forecast_daily_highs.get(local_date),
                "hourly_forecast_temp_c": forecast_values.get(local_time),
                "hourly_observed_temp_c": observation_values.get(local_time),
            }
        )

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "local_time",
                "daily_forecast_high_c",
                "hourly_forecast_temp_c",
                "hourly_observed_temp_c",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
