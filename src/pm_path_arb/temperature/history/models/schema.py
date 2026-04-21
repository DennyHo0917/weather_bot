from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import Field, field_validator

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class HistoryMarketInput(TemperatureBaseModel):
    city: str
    station_name: str
    icao: str | None = None
    iata: str | None = None
    lat: float | None = None
    lon: float | None = None
    timezone: str
    target_date: date
    country: str | None = None
    notes: str | None = None

    @field_validator("icao")
    @classmethod
    def normalize_icao(cls, value: str | None) -> str | None:
        return None if value is None else value.strip().upper() or None

    @field_validator("iata")
    @classmethod
    def normalize_iata(cls, value: str | None) -> str | None:
        return None if value is None else value.strip().upper() or None


class StationMappingRecord(TemperatureBaseModel):
    polymarket_city: str
    settlement_station_name: str
    icao: str | None = None
    iata: str | None = None
    lat: float | None = None
    lon: float | None = None
    timezone: str
    country: str | None = None
    notes: str | None = None
    match_status: str = "matched"
    match_confidence: float | None = None
    matched_by: str | None = None
    provider_station_ids: dict[str, str] = Field(default_factory=dict)

    @property
    def station_id(self) -> str:
        if self.icao:
            return self.icao
        if self.iata:
            return self.iata
        return self.settlement_station_name


class ObservationFetchRequest(TemperatureBaseModel):
    station: StationMappingRecord
    start_date: date
    end_date: date


class ForecastFetchRequest(TemperatureBaseModel):
    station: StationMappingRecord
    start_date: date
    end_date: date
    source_models: tuple[str, ...] = ("best_match",)


class ObservationRawRecord(TemperatureBaseModel):
    station_id: str
    icao: str | None = None
    source: str
    obs_time_utc: datetime
    obs_time_local: str
    temperature_c: float | None = None
    dewpoint_c: float | None = None
    wind_speed_mps: float | None = None
    wind_dir_deg: int | None = None
    cloud_cover_text: str | None = None
    raw_text: str | None = None
    raw_json: str | None = None
    source_priority: int
    qc_flag: str = "ok"


class ObservationHourlyRecord(TemperatureBaseModel):
    station_id: str
    icao: str | None = None
    source: str
    obs_hour_utc: datetime
    obs_hour_local: str
    observation_count: int
    temperature_c_min: float | None = None
    temperature_c_mean: float | None = None
    temperature_c_max: float | None = None
    temperature_c_last: float | None = None
    dewpoint_c_last: float | None = None
    wind_speed_mps_last: float | None = None
    wind_dir_deg_last: int | None = None
    cloud_cover_text_last: str | None = None
    source_priority: int
    qc_flag: str = "ok"


class ObservationDailySummaryRecord(TemperatureBaseModel):
    station_id: str
    icao: str | None = None
    local_date: date
    daily_max_temp_c: float | None = None
    first_time_reach_temp_c: str | None = None
    last_obs_time_utc: datetime | None = None
    last_obs_time_local: str | None = None
    data_completeness: float | None = None
    qc_flag: str = "ok"


class ForecastRawRecord(TemperatureBaseModel):
    station_id: str
    icao: str | None = None
    source: str
    record_type: str
    model_run_time_utc: datetime | None = None
    target_time_utc: datetime | None = None
    target_time_local: str | None = None
    temperature_2m_c: float | None = None
    dewpoint_2m_c: float | None = None
    cloud_cover_pct: float | None = None
    wind_speed_10m: float | None = None
    source_model: str | None = None
    issue_time_utc: datetime | None = None
    valid_from_utc: datetime | None = None
    valid_to_utc: datetime | None = None
    raw_taf: str | None = None
    parsed_taf_json: str | None = None
    raw_json: str | None = None
    source_priority: int
    qc_flag: str = "ok"


class ForecastDailySummaryRecord(TemperatureBaseModel):
    station_id: str
    icao: str | None = None
    local_date: date
    latest_forecast_high_c: float | None = None
    earliest_forecast_high_c: float | None = None
    forecast_run_count: int = 0
    taf_available: bool = False
    qc_flag: str = "ok"


class BackfillManifest(TemperatureBaseModel):
    generated_at: datetime
    history_days: int = 100
    station_mapping_complete: bool = False
    obs_completed_station_ids: list[str] = Field(default_factory=list)
    forecast_completed_station_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
