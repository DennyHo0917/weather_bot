from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pm_path_arb.temperature.history.models.schema import ForecastFetchRequest, ForecastRawRecord
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient
from pm_path_arb.temperature.history.utils.timezone_utils import utc_to_local_iso

_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"


class OpenMeteoHistoricalForecastProvider:
    source = "openmeteo_historical_forecast"
    source_priority = 1

    def __init__(self, *, requester: ResilientHttpClient) -> None:
        self._requester = requester

    def fetch(self, request: ForecastFetchRequest) -> list[ForecastRawRecord]:
        if request.station.lat is None or request.station.lon is None:
            return []

        rows: list[ForecastRawRecord] = []
        for model in request.source_models:
            payload = self._requester.get_json(
                _URL,
                params={
                    "latitude": request.station.lat,
                    "longitude": request.station.lon,
                    "start_date": request.start_date.isoformat(),
                    "end_date": request.end_date.isoformat(),
                    "hourly": "temperature_2m,dew_point_2m,cloud_cover,wind_speed_10m",
                    "temperature_unit": "celsius",
                    "wind_speed_unit": "ms",
                    "timezone": "UTC",
                    "models": model,
                },
            )
            rows.extend(self._parse_payload(request, model, payload))
        return rows

    def _parse_payload(
        self,
        request: ForecastFetchRequest,
        model: str,
        payload: dict[str, Any],
    ) -> list[ForecastRawRecord]:
        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        temperatures = hourly.get("temperature_2m") or []
        dewpoints = hourly.get("dew_point_2m") or []
        cloud_cover = hourly.get("cloud_cover") or []
        wind_speed = hourly.get("wind_speed_10m") or []
        rows: list[ForecastRawRecord] = []
        for index, raw_time in enumerate(times):
            target_time_utc = datetime.fromisoformat(f"{raw_time}+00:00")
            row_payload = {
                "time": raw_time,
                "temperature_2m": _value_at(temperatures, index),
                "dew_point_2m": _value_at(dewpoints, index),
                "cloud_cover": _value_at(cloud_cover, index),
                "wind_speed_10m": _value_at(wind_speed, index),
                "source_model": model,
            }
            rows.append(
                ForecastRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source=self.source,
                    record_type="hourly_forecast",
                    model_run_time_utc=None,
                    target_time_utc=target_time_utc,
                    target_time_local=utc_to_local_iso(target_time_utc, request.station.timezone),
                    temperature_2m_c=_value_at(temperatures, index),
                    dewpoint_2m_c=_value_at(dewpoints, index),
                    cloud_cover_pct=_value_at(cloud_cover, index),
                    wind_speed_10m=_value_at(wind_speed, index),
                    source_model=model,
                    raw_json=json.dumps(row_payload, ensure_ascii=True, sort_keys=True, default=str),
                    source_priority=self.source_priority,
                    qc_flag="ok",
                )
            )
        return rows


def _value_at(values: list[Any], index: int) -> float | None:
    if index >= len(values) or values[index] is None:
        return None
    return float(values[index])
