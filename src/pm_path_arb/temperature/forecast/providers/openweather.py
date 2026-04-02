from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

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


class OpenWeatherForecastProvider:
    provider_id = "openweather"
    provider_kind = ProviderKind.PRIMARY

    def __init__(
        self,
        *,
        api_key: str | SecretStr | None = None,
        host: str = "https://api.openweathermap.org",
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
                provider_name="OpenWeather",
                request=request,
                reason="missing_api_key",
                contract_alignment_mode=request_contract_alignment_mode(request=request),
                metadata={"endpoint_path": "/data/3.0/onecall"},
                fetched_at=fetched_at,
            )

        latitude, longitude = require_coordinates(request=request, provider_id=self.provider_id)
        try:
            response = self._client.get(
                "/data/3.0/onecall",
                params={
                    "lat": latitude,
                    "lon": longitude,
                    "appid": self._api_key,
                    "units": "metric",
                    "exclude": "minutely,alerts,current",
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

        hourly_points = self._parse_hourly_points(payload=payload, request=request)
        weather_metadata = self._parse_hourly_weather_metadata(payload=payload, request=request)
        daily_high = self._parse_daily_high(payload)
        if daily_high is None and hourly_points:
            daily_high = max(point.temp_c for point in hourly_points)
        if daily_high is None:
            raise ExternalApiUnavailableError(
                f"{self.provider_id} did not return a usable daily maximum for {request.city_key}"
            )

        return build_provider_forecast(
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="OpenWeather",
            request=request,
            fetched_at=fetched_at,
            high_c=daily_high,
            hourly_points=hourly_points,
            contract_alignment_mode=request_contract_alignment_mode(request=request),
            metadata={
                "endpoint_path": "/data/3.0/onecall",
                "timezone": str(payload.get("timezone") or request.timezone),
                "provider_timestamp_source": "fetched_at",
                "latitude": str(latitude),
                "longitude": str(longitude),
                **weather_metadata,
            },
        )

    @staticmethod
    def _parse_daily_high(payload: dict[str, Any]) -> Decimal | None:
        daily = payload.get("daily")
        if not isinstance(daily, list):
            return None
        for item in daily:
            if not isinstance(item, dict):
                continue
            temp = item.get("temp")
            if isinstance(temp, dict) and temp.get("max") is not None:
                return Decimal(str(temp["max"]))
            if item.get("temp") is not None and not isinstance(item.get("temp"), dict):
                return Decimal(str(item["temp"]))
        return None

    @staticmethod
    def _parse_hourly_points(
        *,
        payload: dict[str, Any],
        request: ForecastRequest,
    ) -> list:
        hourly = payload.get("hourly")
        if not isinstance(hourly, list):
            return []
        raw_points = []
        for item in hourly:
            if not isinstance(item, dict):
                continue
            raw_dt = item.get("dt")
            if raw_dt is None:
                continue
            try:
                ts = datetime.fromtimestamp(int(raw_dt), tz=UTC).isoformat()
            except Exception:
                continue
            raw_points.append((ts, item.get("temp")))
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
        hourly = payload.get("hourly")
        if not isinstance(hourly, list):
            return {}
        raw_rows: list[tuple[Any, dict[str, Any]]] = []
        for item in hourly:
            if not isinstance(item, dict):
                continue
            raw_dt = item.get("dt")
            if raw_dt is None:
                continue
            try:
                ts = datetime.fromtimestamp(int(raw_dt), tz=UTC).isoformat()
            except Exception:
                continue
            raw_rows.append(
                (
                    ts,
                    {
                        "wind_speed": item.get("wind_speed"),
                        "wind_gust": item.get("wind_gust"),
                        "humidity": item.get("humidity"),
                        "dew_point_c": item.get("dew_point"),
                        "cloud_cover": item.get("clouds"),
                        "precip_probability": (
                            None
                            if item.get("pop") is None
                            else Decimal(str(item["pop"])) * Decimal("100")
                        ),
                        "precip_amount": (
                            item.get("rain", {}).get("1h")
                            if isinstance(item.get("rain"), dict)
                            else item.get("snow", {}).get("1h")
                            if isinstance(item.get("snow"), dict)
                            else None
                        ),
                        "pressure": item.get("pressure"),
                    },
                )
            )
        return aggregate_hourly_weather_metadata(
            raw_rows=raw_rows,
            timezone_name=request.timezone,
            target_date=request.target_date,
        )
