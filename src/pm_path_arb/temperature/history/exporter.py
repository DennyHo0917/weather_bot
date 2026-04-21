from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from pm_path_arb.temperature.history.models.schema import (
    ForecastDailySummaryRecord,
    ForecastRawRecord,
    ObservationDailySummaryRecord,
    ObservationHourlyRecord,
    ObservationRawRecord,
    StationMappingRecord,
)
from pm_path_arb.temperature.history.utils.timezone_utils import utc_to_local_date, utc_to_local_iso


class HistoryDatasetExporter:
    def __init__(self, output_dir: str | Path) -> None:
        self._output_dir = Path(output_dir)
        self._output_dir.mkdir(parents=True, exist_ok=True)

    def export_station_mapping(self, records: list[StationMappingRecord]) -> tuple[Path, Path]:
        rows = [
            {
                "polymarket_city": record.polymarket_city,
                "settlement_station_name": record.settlement_station_name,
                "icao": record.icao,
                "iata": record.iata,
                "lat": record.lat,
                "lon": record.lon,
                "timezone": record.timezone,
                "country": record.country,
                "notes": record.notes,
                "match_status": record.match_status,
                "match_confidence": record.match_confidence,
                "matched_by": record.matched_by,
            }
            for record in records
        ]
        csv_path = self._output_dir / "station_mapping.csv"
        parquet_path = self._output_dir / "station_mapping.parquet"
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else _station_mapping_fields())
            writer.writeheader()
            writer.writerows(rows)
        self._write_parquet(parquet_path, rows, _station_mapping_fields())
        return csv_path, parquet_path

    def export_observations(
        self,
        raw_records: list[ObservationRawRecord],
        station_timezones: dict[str, str],
    ) -> dict[str, Path]:
        raw_records = self._mark_observation_qc(raw_records)
        hourly_records = self._aggregate_hourly(raw_records)
        daily_summary = self._summarize_observations(raw_records, station_timezones)

        raw_path = self._output_dir / "observations_raw.parquet"
        hourly_path = self._output_dir / "observations_hourly.parquet"
        daily_path = self._output_dir / "observations_daily_summary.parquet"
        self._write_parquet(raw_path, [record.model_dump(mode="python") for record in raw_records], _observation_raw_fields())
        self._write_parquet(hourly_path, [record.model_dump(mode="python") for record in hourly_records], _observation_hourly_fields())
        self._write_parquet(
            daily_path,
            [record.model_dump(mode="python") for record in daily_summary],
            _observation_daily_fields(),
        )
        return {
            "observations_raw": raw_path,
            "observations_hourly": hourly_path,
            "observations_daily_summary": daily_path,
        }

    def export_forecasts(
        self,
        raw_records: list[ForecastRawRecord],
        station_timezones: dict[str, str],
    ) -> dict[str, Path]:
        raw_records = self._mark_forecast_qc(raw_records)
        daily_summary = self._summarize_forecasts(raw_records, station_timezones)
        raw_path = self._output_dir / "forecasts_raw.parquet"
        daily_path = self._output_dir / "forecasts_daily_summary.parquet"
        self._write_parquet(raw_path, [record.model_dump(mode="python") for record in raw_records], _forecast_raw_fields())
        self._write_parquet(
            daily_path,
            [record.model_dump(mode="python") for record in daily_summary],
            _forecast_daily_fields(),
        )
        return {
            "forecasts_raw": raw_path,
            "forecasts_daily_summary": daily_path,
        }

    def _write_parquet(self, path: Path, rows: list[dict], field_names: list[str]) -> None:
        if rows:
            table = pa.Table.from_pylist(rows)
        else:
            table = pa.Table.from_pydict({field: [] for field in field_names})
        pq.write_table(table, path)

    def _aggregate_hourly(self, raw_records: list[ObservationRawRecord]) -> list[ObservationHourlyRecord]:
        grouped: dict[tuple[str, str | None, str, object], list[ObservationRawRecord]] = defaultdict(list)
        for record in raw_records:
            obs_hour_utc = record.obs_time_utc.replace(minute=0, second=0, microsecond=0)
            grouped[(record.station_id, record.icao, record.source, obs_hour_utc)].append(record)

        hourly_records: list[ObservationHourlyRecord] = []
        for (station_id, icao, source, obs_hour_utc), group in grouped.items():
            sorted_group = sorted(group, key=lambda item: item.obs_time_utc)
            temperatures = [item.temperature_c for item in sorted_group if item.temperature_c is not None]
            last = sorted_group[-1]
            hourly_records.append(
                ObservationHourlyRecord(
                    station_id=station_id,
                    icao=icao,
                    source=source,
                    obs_hour_utc=obs_hour_utc,
                    obs_hour_local=last.obs_time_local[:13] + ":00:00" + last.obs_time_local[19:],
                    observation_count=len(sorted_group),
                    temperature_c_min=min(temperatures) if temperatures else None,
                    temperature_c_mean=round(fmean(temperatures), 3) if temperatures else None,
                    temperature_c_max=max(temperatures) if temperatures else None,
                    temperature_c_last=last.temperature_c,
                    dewpoint_c_last=last.dewpoint_c,
                    wind_speed_mps_last=last.wind_speed_mps,
                    wind_dir_deg_last=last.wind_dir_deg,
                    cloud_cover_text_last=last.cloud_cover_text,
                    source_priority=min(item.source_priority for item in sorted_group),
                    qc_flag=_worst_qc_flag(item.qc_flag for item in sorted_group),
                )
            )
        return sorted(hourly_records, key=lambda item: (item.obs_hour_utc, item.station_id, item.source))

    def _summarize_observations(
        self,
        raw_records: list[ObservationRawRecord],
        station_timezones: dict[str, str],
    ) -> list[ObservationDailySummaryRecord]:
        grouped: dict[tuple[str, str | None, object], list[ObservationRawRecord]] = defaultdict(list)
        for record in raw_records:
            timezone_name = station_timezones[record.station_id]
            grouped[(record.station_id, record.icao, utc_to_local_date(record.obs_time_utc, timezone_name))].append(record)

        summaries: list[ObservationDailySummaryRecord] = []
        for (station_id, icao, local_date), group in grouped.items():
            timezone_name = station_timezones[station_id]
            priority = min(item.source_priority for item in group)
            primary = sorted(
                [item for item in group if item.source_priority == priority],
                key=lambda item: item.obs_time_utc,
            )
            temperatures = [item.temperature_c for item in primary if item.temperature_c is not None]
            first_reach_map: dict[str, str] = {}
            if temperatures:
                threshold_min = math.floor(min(temperatures))
                threshold_max = math.floor(max(temperatures))
                for threshold in range(threshold_min, threshold_max + 1):
                    match = next((item for item in primary if (item.temperature_c or -9999) >= threshold), None)
                    if match is not None:
                        first_reach_map[str(threshold)] = match.obs_time_local

            last_obs = max(primary, key=lambda item: item.obs_time_utc, default=None)
            primary_hours = {
                item.obs_time_utc.astimezone(ZoneInfo(timezone_name)).hour
                for item in primary
            }
            qc_flag = "ok"
            alternate_max = [
                item.temperature_c
                for item in group
                if item.source_priority > priority and item.temperature_c is not None
            ]
            if temperatures and alternate_max:
                if max(alternate_max) != max(temperatures):
                    qc_flag = "source_conflict"
            elif not temperatures:
                qc_flag = "missing"

            summaries.append(
                ObservationDailySummaryRecord(
                    station_id=station_id,
                    icao=icao,
                    local_date=local_date,
                    daily_max_temp_c=max(temperatures) if temperatures else None,
                    first_time_reach_temp_c=json.dumps(first_reach_map, ensure_ascii=True, sort_keys=True),
                    last_obs_time_utc=None if last_obs is None else last_obs.obs_time_utc,
                    last_obs_time_local=None if last_obs is None else last_obs.obs_time_local,
                    data_completeness=round(len(primary_hours) / 24.0, 4) if primary else None,
                    qc_flag=qc_flag,
                )
            )
        return sorted(summaries, key=lambda item: (item.local_date, item.station_id))

    def _summarize_forecasts(
        self,
        raw_records: list[ForecastRawRecord],
        station_timezones: dict[str, str],
    ) -> list[ForecastDailySummaryRecord]:
        hourly_records = [record for record in raw_records if record.record_type == "hourly_forecast" and record.target_time_utc is not None]
        taf_records = [record for record in raw_records if record.record_type == "taf"]
        grouped: dict[tuple[str, str | None, object], list[ForecastRawRecord]] = defaultdict(list)
        for record in hourly_records:
            timezone_name = station_timezones[record.station_id]
            grouped[(record.station_id, record.icao, utc_to_local_date(record.target_time_utc, timezone_name))].append(record)

        summaries: list[ForecastDailySummaryRecord] = []
        for (station_id, icao, local_date), group in grouped.items():
            priority = min(item.source_priority for item in group)
            primary = [item for item in group if item.source_priority == priority]
            runs: dict[str, list[ForecastRawRecord]] = defaultdict(list)
            for record in primary:
                run_key = (
                    record.model_run_time_utc.isoformat()
                    if record.model_run_time_utc is not None
                    else f"{record.source_model or 'default'}:{local_date.isoformat()}"
                )
                runs[run_key].append(record)

            ordered_runs = sorted(
                runs.items(),
                key=lambda item: item[1][0].model_run_time_utc or item[1][0].target_time_utc,
            )
            earliest_high = _daily_run_high(ordered_runs[0][1]) if ordered_runs else None
            latest_high = _daily_run_high(ordered_runs[-1][1]) if ordered_runs else None

            taf_available = any(
                _taf_touches_local_date(record, local_date, station_timezones[station_id])
                for record in taf_records
                if record.station_id == station_id
            )
            summaries.append(
                ForecastDailySummaryRecord(
                    station_id=station_id,
                    icao=icao,
                    local_date=local_date,
                    latest_forecast_high_c=latest_high,
                    earliest_forecast_high_c=earliest_high,
                    forecast_run_count=len(ordered_runs),
                    taf_available=taf_available,
                    qc_flag="missing" if not ordered_runs else "ok",
                )
            )
        return sorted(summaries, key=lambda item: (item.local_date, item.station_id))

    def _mark_observation_qc(self, records: list[ObservationRawRecord]) -> list[ObservationRawRecord]:
        grouped: dict[tuple[str, object], list[ObservationRawRecord]] = defaultdict(list)
        for record in records:
            grouped[(record.station_id, record.obs_time_utc)].append(record)

        marked: list[ObservationRawRecord] = []
        for group in grouped.values():
            signatures = {
                (
                    record.temperature_c,
                    record.dewpoint_c,
                    record.wind_speed_mps,
                    record.wind_dir_deg,
                    record.cloud_cover_text,
                    record.raw_text,
                )
                for record in group
            }
            if len(signatures) > 1 and len(group) > 1:
                qc = "source_conflict"
            elif len(group) > 1:
                qc = "duplicate"
            else:
                qc = group[0].qc_flag
            marked.extend([record.model_copy(update={"qc_flag": qc if qc != "ok" else record.qc_flag}) for record in group])
        return sorted(marked, key=lambda item: (item.obs_time_utc, item.station_id, item.source))

    def _mark_forecast_qc(self, records: list[ForecastRawRecord]) -> list[ForecastRawRecord]:
        grouped: dict[tuple[str, str, object], list[ForecastRawRecord]] = defaultdict(list)
        for record in records:
            grouped[(record.station_id, record.record_type, record.target_time_utc or record.issue_time_utc)].append(record)

        marked: list[ForecastRawRecord] = []
        for group in grouped.values():
            signatures = {
                (
                    record.temperature_2m_c,
                    record.dewpoint_2m_c,
                    record.cloud_cover_pct,
                    record.wind_speed_10m,
                    record.raw_taf,
                )
                for record in group
            }
            if len(signatures) > 1 and len(group) > 1:
                qc = "source_conflict"
            elif len(group) > 1:
                qc = "duplicate"
            else:
                qc = group[0].qc_flag
            marked.extend([record.model_copy(update={"qc_flag": qc if qc != "ok" else record.qc_flag}) for record in group])
        return sorted(marked, key=lambda item: (item.target_time_utc or item.issue_time_utc, item.station_id, item.source))


def _worst_qc_flag(flags) -> str:
    ordered = ["ok", "missing", "duplicate", "parse_error", "source_conflict"]
    values = list(flags)
    return max(values, key=lambda value: ordered.index(value) if value in ordered else len(ordered))


def _daily_run_high(records: list[ForecastRawRecord]) -> float | None:
    values = [record.temperature_2m_c for record in records if record.temperature_2m_c is not None]
    return max(values) if values else None


def _taf_touches_local_date(record: ForecastRawRecord, local_date, timezone_name: str) -> bool:
    if record.issue_time_utc is not None and utc_to_local_date(record.issue_time_utc, timezone_name) == local_date:
        return True
    if record.valid_from_utc is not None and utc_to_local_date(record.valid_from_utc, timezone_name) == local_date:
        return True
    if record.valid_to_utc is not None and utc_to_local_date(record.valid_to_utc, timezone_name) == local_date:
        return True
    return False


def _station_mapping_fields() -> list[str]:
    return [
        "polymarket_city",
        "settlement_station_name",
        "icao",
        "iata",
        "lat",
        "lon",
        "timezone",
        "country",
        "notes",
        "match_status",
        "match_confidence",
        "matched_by",
    ]


def _observation_raw_fields() -> list[str]:
    return list(ObservationRawRecord.model_fields.keys())


def _observation_hourly_fields() -> list[str]:
    return list(ObservationHourlyRecord.model_fields.keys())


def _observation_daily_fields() -> list[str]:
    return list(ObservationDailySummaryRecord.model_fields.keys())


def _forecast_raw_fields() -> list[str]:
    return list(ForecastRawRecord.model_fields.keys())


def _forecast_daily_fields() -> list[str]:
    return list(ForecastDailySummaryRecord.model_fields.keys())
