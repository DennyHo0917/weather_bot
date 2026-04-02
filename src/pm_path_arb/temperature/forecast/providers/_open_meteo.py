from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.normalization import (
    aggregate_hourly_weather_metadata,
    build_hourly_points,
    build_provider_forecast,
    require_coordinates,
    request_contract_alignment_mode,
)
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


class OpenMeteoForecastApiClient:
    def __init__(
        self,
        *,
        endpoint_path: str,
        provider_id: str,
        provider_name: str,
        provider_kind: ProviderKind,
        host: str = "https://api.open-meteo.com",
        timeout_s: float = 20.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._endpoint_path = endpoint_path
        self._provider_id = provider_id
        self._provider_name = provider_name
        self._provider_kind = provider_kind
        self._client = http_client or httpx.Client(
            base_url=host.rstrip("/"),
            timeout=timeout_s,
            headers={"User-Agent": "pm-temperature-bot"},
        )

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        latitude, longitude = require_coordinates(request=request, provider_id=self._provider_id)

        fetched_at = datetime.now(UTC)
        try:
            response = self._client.get(
                self._endpoint_path,
                params={
                    "latitude": latitude,
                    "longitude": longitude,
                    "timezone": request.timezone,
                    "start_date": request.target_date.isoformat(),
                    "end_date": request.target_date.isoformat(),
                    "daily": "temperature_2m_max",
                    "hourly": ",".join(
                        [
                            "temperature_2m",
                            "relative_humidity_2m",
                            "dew_point_2m",
                            "cloud_cover",
                            "precipitation_probability",
                            "precipitation",
                            "surface_pressure",
                            "wind_speed_10m",
                            "wind_gusts_10m",
                        ]
                    ),
                    "temperature_unit": "celsius",
                },
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise ExternalApiUnavailableError(
                f"{self._provider_id} forecast request failed for {request.city_key}: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise ExternalApiUnavailableError(
                f"{self._provider_id} returned a non-object payload for {request.city_key}"
            )

        hourly_points = self._parse_hourly_points(payload=payload, request=request)
        weather_metadata = self._parse_hourly_weather_metadata(payload=payload, request=request)
        daily_high = self._parse_daily_high(payload=payload)
        if daily_high is None and hourly_points:
            daily_high = max(point.temp_c for point in hourly_points)
        if daily_high is None:
            raise ExternalApiUnavailableError(
                f"{self._provider_id} did not return a usable daily maximum for {request.city_key}"
            )

        return build_provider_forecast(
            provider_id=self._provider_id,
            provider_kind=self._provider_kind,
            provider_name=self._provider_name,
            request=request,
            fetched_at=fetched_at,
            high_c=daily_high,
            hourly_points=hourly_points,
            contract_alignment_mode=request_contract_alignment_mode(request=request),
            metadata={
                "endpoint_path": self._endpoint_path,
                "timezone": str(payload.get("timezone") or request.timezone),
                "latitude": str(latitude),
                "longitude": str(longitude),
                "provider_timestamp_source": "fetched_at",
                **weather_metadata,
            },
        )

    @staticmethod
    def _parse_daily_high(payload: dict[str, Any]) -> Decimal | None:
        daily = payload.get("daily")
        if not isinstance(daily, dict):
            return None
        values = daily.get("temperature_2m_max")
        if not isinstance(values, list):
            return None
        for value in values:
            if value is None:
                continue
            return Decimal(str(value))
        return None

    @staticmethod
    def _parse_hourly_points(
        *,
        payload: dict[str, Any],
        request: ForecastRequest,
    ) -> list:
        hourly = payload.get("hourly")
        if not isinstance(hourly, dict):
            return []
        times = hourly.get("time")
        temps = hourly.get("temperature_2m")
        if not isinstance(times, list) or not isinstance(temps, list) or len(times) != len(temps):
            return []
        return build_hourly_points(
            raw_points=zip(times, temps, strict=False),
            timezone_name=request.timezone,
            target_date=request.target_date,
        )

    @staticmethod
    def _parse_hourly_weather_metadata(
        *,
        payload: dict[str, Any],
        request: ForecastRequest,
    ) -> dict[str, str]:
        hourly = payload.get("hourly")
        if not isinstance(hourly, dict):
            return {}
        times = hourly.get("time")
        if not isinstance(times, list):
            return {}
        rows: list[tuple[Any, dict[str, Any]]] = []
        for index, raw_time in enumerate(times):
            rows.append(
                (
                    raw_time,
                    {
                        "wind_speed": _value_at(hourly.get("wind_speed_10m"), index),
                        "wind_gust": _value_at(hourly.get("wind_gusts_10m"), index),
                        "humidity": _value_at(hourly.get("relative_humidity_2m"), index),
                        "dew_point_c": _value_at(hourly.get("dew_point_2m"), index),
                        "cloud_cover": _value_at(hourly.get("cloud_cover"), index),
                        "precip_probability": _value_at(
                            hourly.get("precipitation_probability"),
                            index,
                        ),
                        "precip_amount": _value_at(hourly.get("precipitation"), index),
                        "pressure": _value_at(hourly.get("surface_pressure"), index),
                    },
                )
            )
        return aggregate_hourly_weather_metadata(
            raw_rows=rows,
            timezone_name=request.timezone,
            target_date=request.target_date,
        )


def _value_at(values: Any, index: int) -> Any:
    if not isinstance(values, list) or index >= len(values):
        return None
    return values[index]
