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


class AccuWeatherForecastProvider:
    provider_id = "accuweather"
    provider_kind = ProviderKind.PRIMARY

    def __init__(
        self,
        *,
        api_key: str | SecretStr | None = None,
        host: str = "https://dataservice.accuweather.com",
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
                provider_name="AccuWeather",
                request=request,
                reason="missing_api_key",
                contract_alignment_mode=request_contract_alignment_mode(request=request),
                metadata={"location_endpoint": "/locations/v1/cities/geoposition/search"},
                fetched_at=fetched_at,
            )

        latitude, longitude = require_coordinates(request=request, provider_id=self.provider_id)
        try:
            location_key = self._lookup_location_key(latitude=latitude, longitude=longitude)
            daily_payload = self._client.get(
                f"/forecasts/v1/daily/1day/{location_key}",
                params={
                    "apikey": self._api_key,
                    "metric": "true",
                    "details": "true",
                },
            )
            daily_payload.raise_for_status()
            daily = daily_payload.json()
            hourly_payload = self._client.get(
                f"/forecasts/v1/hourly/12hour/{location_key}",
                params={
                    "apikey": self._api_key,
                    "metric": "true",
                    "details": "true",
                },
            )
            hourly_payload.raise_for_status()
            hourly = hourly_payload.json()
        except Exception as exc:
            raise ExternalApiUnavailableError(
                f"{self.provider_id} forecast request failed for {request.city_key}: {exc}"
            ) from exc

        daily_high = self._parse_daily_high(daily)
        hourly_points = self._parse_hourly_points(hourly=hourly, request=request)
        weather_metadata = self._parse_hourly_weather_metadata(hourly=hourly, request=request)
        if daily_high is None and hourly_points:
            daily_high = max(point.temp_c for point in hourly_points)
        if daily_high is None:
            raise ExternalApiUnavailableError(
                f"{self.provider_id} did not return a usable daily maximum for {request.city_key}"
            )

        return build_provider_forecast(
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="AccuWeather",
            request=request,
            fetched_at=fetched_at,
            high_c=daily_high,
            hourly_points=hourly_points,
            contract_alignment_mode=request_contract_alignment_mode(request=request),
            metadata={
                "location_endpoint": "/locations/v1/cities/geoposition/search",
                "daily_endpoint": f"/forecasts/v1/daily/1day/{location_key}",
                "hourly_endpoint": f"/forecasts/v1/hourly/12hour/{location_key}",
                "provider_timestamp_source": "fetched_at",
                "latitude": str(latitude),
                "longitude": str(longitude),
                **weather_metadata,
            },
        )

    def _lookup_location_key(self, *, latitude: float, longitude: float) -> str:
        response = self._client.get(
            "/locations/v1/cities/geoposition/search",
            params={
                "apikey": self._api_key,
                "q": f"{latitude},{longitude}",
            },
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get("Key"):
            raise ExternalApiUnavailableError("accuweather location key lookup failed")
        return str(payload["Key"])

    @staticmethod
    def _parse_daily_high(payload: Any) -> Decimal | None:
        if not isinstance(payload, dict):
            return None
        items = payload.get("DailyForecasts")
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            temperature = item.get("Temperature")
            if not isinstance(temperature, dict):
                continue
            maximum = temperature.get("Maximum")
            if isinstance(maximum, dict) and maximum.get("Value") is not None:
                return Decimal(str(maximum["Value"]))
        return None

    @staticmethod
    def _parse_hourly_points(*, hourly: Any, request: ForecastRequest) -> list:
        if not isinstance(hourly, list):
            return []
        raw_points = []
        for item in hourly:
            if not isinstance(item, dict):
                continue
            raw_points.append(
                (
                    item.get("DateTime"),
                    item.get("Temperature", {}).get("Value") if isinstance(item.get("Temperature"), dict) else None,
                )
            )
        return build_hourly_points(
            raw_points=raw_points,
            timezone_name=request.timezone,
            target_date=request.target_date,
        )

    @staticmethod
    def _parse_hourly_weather_metadata(*, hourly: Any, request: ForecastRequest) -> dict[str, str]:
        if not isinstance(hourly, list):
            return {}
        raw_rows: list[tuple[Any, dict[str, Any]]] = []
        for item in hourly:
            if not isinstance(item, dict):
                continue
            raw_rows.append(
                (
                    item.get("DateTime"),
                    {
                        "wind_speed": (
                            item.get("Wind", {}).get("Speed", {}).get("Value")
                            if isinstance(item.get("Wind"), dict)
                            else None
                        ),
                        "wind_gust": (
                            item.get("WindGust", {}).get("Speed", {}).get("Value")
                            if isinstance(item.get("WindGust"), dict)
                            else None
                        ),
                        "humidity": item.get("RelativeHumidity"),
                        "dew_point_c": (
                            item.get("DewPoint", {}).get("Value")
                            if isinstance(item.get("DewPoint"), dict)
                            else None
                        ),
                        "cloud_cover": item.get("CloudCover"),
                        "precip_probability": item.get("PrecipitationProbability"),
                        "precip_amount": (
                            item.get("TotalLiquid", {}).get("Value")
                            if isinstance(item.get("TotalLiquid"), dict)
                            else None
                        ),
                        "pressure": (
                            item.get("Pressure", {}).get("Metric", {}).get("Value")
                            if isinstance(item.get("Pressure"), dict)
                            else None
                        ),
                    },
                )
            )
        return aggregate_hourly_weather_metadata(
            raw_rows=raw_rows,
            timezone_name=request.timezone,
            target_date=request.target_date,
        )
