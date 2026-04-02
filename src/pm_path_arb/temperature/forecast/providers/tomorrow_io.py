from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Iterable

import httpx
from pydantic import SecretStr

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.normalization import (
    aggregate_hourly_weather_metadata,
    build_disabled_provider_forecast,
    build_hourly_points,
    build_provider_forecast,
    require_coordinates,
    request_contract_alignment_mode,
)
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


def _iter_timeline_points(payload: dict[str, Any], key: str) -> Iterable[dict[str, Any]]:
    timelines = payload.get("timelines")
    if isinstance(timelines, dict):
        items = timelines.get(key)
        if isinstance(items, list):
            return items
    items = payload.get(key)
    if isinstance(items, list):
        return items
    return ()


class TomorrowIoForecastProvider:
    provider_id = "tomorrow_io"
    provider_kind = ProviderKind.PRIMARY

    def __init__(
        self,
        *,
        api_key: str | SecretStr | None = None,
        host: str = "https://api.tomorrow.io",
        timeout_s: float = 20.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._api_key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
        self._client = http_client or httpx.Client(
            base_url=host.rstrip("/"),
            timeout=timeout_s,
            headers={"User-Agent": "pm-temperature-bot"},
        )

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        fetched_at = datetime.now(UTC)
        if not self._api_key:
            return build_disabled_provider_forecast(
                provider_id=self.provider_id,
                provider_kind=self.provider_kind,
                provider_name="Tomorrow.io",
                request=request,
                reason="missing_api_key",
                contract_alignment_mode=request_contract_alignment_mode(request=request),
                metadata={"endpoint_path": "/v4/weather/forecast"},
                fetched_at=fetched_at,
            )

        latitude, longitude = require_coordinates(request=request, provider_id=self.provider_id)
        try:
            response = self._client.get(
                "/v4/weather/forecast",
                params={
                    "location": f"{latitude},{longitude}",
                    "units": "metric",
                    "timesteps": "1h,1d",
                    "timezone": request.timezone,
                    "apikey": self._api_key,
                },
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise ExternalApiUnavailableError(
                f"{self.provider_id} forecast request failed for {request.city_key}: {exc}"
            ) from exc

        if not isinstance(payload, dict):
            raise ExternalApiUnavailableError(
                f"{self.provider_id} returned a non-object payload for {request.city_key}"
            )

        daily_high = self._parse_daily_high(payload)
        hourly_points = self._parse_hourly_points(payload=payload, request=request)
        weather_metadata = self._parse_hourly_weather_metadata(payload=payload, request=request)
        if daily_high is None and hourly_points:
            daily_high = max(point.temp_c for point in hourly_points)
        if daily_high is None:
            raise ExternalApiUnavailableError(
                f"{self.provider_id} did not return a usable daily maximum for {request.city_key}"
            )

        return build_provider_forecast(
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="Tomorrow.io",
            request=request,
            fetched_at=fetched_at,
            high_c=daily_high,
            hourly_points=hourly_points,
            contract_alignment_mode=request_contract_alignment_mode(request=request),
            metadata={
                "endpoint_path": "/v4/weather/forecast",
                "timezone": request.timezone,
                "provider_timestamp_source": "fetched_at",
                "latitude": str(latitude),
                "longitude": str(longitude),
                **weather_metadata,
            },
        )

    @staticmethod
    def _parse_daily_high(payload: dict[str, Any]) -> Decimal | None:
        for entry in _iter_timeline_points(payload, "daily"):
            if not isinstance(entry, dict):
                continue
            values = entry.get("values")
            if not isinstance(values, dict):
                continue
            for key in ("temperatureMax", "temperatureApparentMax", "temperature"):
                value = values.get(key)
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
        raw_points: list[tuple[Any, Any]] = []
        for entry in _iter_timeline_points(payload, "hourly"):
            if not isinstance(entry, dict):
                continue
            values = entry.get("values")
            if not isinstance(values, dict):
                continue
            raw_points.append((entry.get("time") or entry.get("startTime"), values.get("temperature")))
        return build_hourly_points(
            raw_points=raw_points,
            timezone_name=request.timezone,
            target_date=request.target_date,
        )

    @staticmethod
    def _parse_hourly_weather_metadata(
        *,
        payload: dict[str, Any],
        request: ForecastRequest,
    ) -> dict[str, str]:
        raw_rows: list[tuple[Any, dict[str, Any]]] = []
        for entry in _iter_timeline_points(payload, "hourly"):
            if not isinstance(entry, dict):
                continue
            values = entry.get("values")
            if not isinstance(values, dict):
                continue
            raw_rows.append(
                (
                    entry.get("time") or entry.get("startTime"),
                    {
                        "wind_speed": values.get("windSpeed"),
                        "wind_gust": values.get("windGust"),
                        "humidity": values.get("humidity"),
                        "dew_point_c": values.get("dewPoint"),
                        "cloud_cover": values.get("cloudCover"),
                        "precip_probability": values.get("precipitationProbability"),
                        "precip_amount": values.get("precipitationIntensity"),
                        "pressure": values.get("pressureSurfaceLevel"),
                    },
                )
            )
        return aggregate_hourly_weather_metadata(
            raw_rows=raw_rows,
            timezone_name=request.timezone,
            target_date=request.target_date,
        )
