from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.models.forecasts import OfficialForecastSnapshot
from pm_path_arb.weather.models import ResolvedCity
from pm_path_arb.weather.wunderground import WundergroundTemperatureProvider

_WUNDERGROUND_HOSTS = {"wunderground.com"}
_WEATHER_GOV_HOSTS = {"weather.gov", "noaa.gov"}
_WEATHER_GOV_HK_HOSTS = {"weather.gov.hk"}
_SAME_DAY_FORECAST_START_HOUR = 1
_WUNDERGROUND_DAILY_HOURLY_MISMATCH_THRESHOLD_F = Decimal("2")


def _fahrenheit_to_celsius(value_f: Decimal) -> Decimal:
    return ((value_f - Decimal("32")) * Decimal("5")) / Decimal("9")


def _wunderground_daily_hourly_mismatch_reason(
    *,
    daily_high_f: Decimal,
    hourly_high_f: Decimal,
) -> str | None:
    if abs(daily_high_f - hourly_high_f) <= _WUNDERGROUND_DAILY_HOURLY_MISMATCH_THRESHOLD_F:
        return None
    return (
        "wunderground_daily_hourly_mismatch:"
        f"daily={daily_high_f}:hourly={hourly_high_f}"
    )


class TemperatureOfficialForecastService:
    def __init__(
        self,
        *,
        wunderground_provider: WundergroundTemperatureProvider | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._client = http_client or httpx.Client(
            timeout=20.0,
            headers={"User-Agent": "Mozilla/5.0 pm-temperature-bot"},
        )
        self._wunderground_provider = wunderground_provider or WundergroundTemperatureProvider(
            http_client=self._client
        )

    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialForecastSnapshot | None:
        resolution_source = request.resolution_source
        if resolution_source is None:
            return None
        local_now = built_at.astimezone(ZoneInfo(request.timezone))
        local_today = local_now.date()
        if request.target_date < local_today:
            return None
        if (
            request.target_date == local_today
            and local_now.hour < _SAME_DAY_FORECAST_START_HOUR
        ):
            return None
        hostname = str(resolution_source.source_name or "").casefold()
        if hostname in _WUNDERGROUND_HOSTS:
            return self._fetch_wunderground(request=request, built_at=built_at)
        if hostname in _WEATHER_GOV_HOSTS:
            return self._fetch_weather_gov(request=request, built_at=built_at)
        if hostname in _WEATHER_GOV_HK_HOSTS:
            return self._fetch_weather_gov_hk(request=request, built_at=built_at)
        return self._unsupported_snapshot(
            request=request,
            built_at=built_at,
            reason="unsupported_official_forecast_source",
        )

    def _fetch_wunderground(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialForecastSnapshot:
        city = ResolvedCity(
            city_key=request.city_key,
            requested_name=request.display_name,
            display_name=request.display_name,
            timezone=request.timezone,
            latitude=float(request.latitude or 0),
            longitude=float(request.longitude or 0),
            country_code=None,
            country=None,
            admin1=None,
            reference_unit="F",
            wunderground_url=str(request.resolution_source.url or ""),
            market_terms=(request.city_key,),
        )
        try:
            reference = self._wunderground_provider.fetch_daily_high(
                city=city,
                target_date=request.target_date,
                source_url=request.resolution_source.url,
            )
        except ExternalApiUnavailableError as exc:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=str(exc),
            )
        except Exception as exc:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=str(exc),
            )
        if reference.hourly_high_f is not None:
            mismatch_reason = _wunderground_daily_hourly_mismatch_reason(
                daily_high_f=reference.high_f,
                hourly_high_f=reference.hourly_high_f,
            )
            if mismatch_reason is not None:
                return self._failed_snapshot(
                    request=request,
                    built_at=built_at,
                    reason=mismatch_reason,
                )
        return OfficialForecastSnapshot(
            forecast_id=(
                f"official-forecast:wunderground:{request.city_key}:"
                f"{request.target_date.isoformat()}:{built_at.isoformat()}"
            ),
            source_name="wunderground.com",
            source_url=reference.source_url,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            predicted_high_c=reference.high_c,
            predicted_high_ref=reference.high_f,
            reference_unit="F",
            metadata={
                "adapter": "wunderground",
                "hourly_source_url": reference.hourly_source_url,
                "hourly_high_f": None if reference.hourly_high_f is None else str(reference.hourly_high_f),
                "hourly_high_c": None if reference.hourly_high_c is None else str(reference.hourly_high_c),
            },
        )

    def _fetch_weather_gov(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialForecastSnapshot:
        if request.latitude is None or request.longitude is None:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_missing_coordinates",
            )
        points_response = self._client.get(
            f"https://api.weather.gov/points/{request.latitude},{request.longitude}",
            headers={"User-Agent": "pm-temperature-bot (official-forecast)"},
        )
        if points_response.status_code >= 400:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=f"weather_gov_points_http_{points_response.status_code}",
            )
        forecast_url = (
            points_response.json()
            .get("properties", {})
            .get("forecastHourly")
        )
        if not forecast_url:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_missing_hourly_forecast_url",
            )
        forecast_response = self._client.get(
            forecast_url,
            headers={"User-Agent": "pm-temperature-bot (official-forecast)"},
        )
        if forecast_response.status_code >= 400:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=f"weather_gov_hourly_http_{forecast_response.status_code}",
            )
        periods = forecast_response.json().get("properties", {}).get("periods", [])
        local_timezone = ZoneInfo(request.timezone)
        temperatures_c: list[Decimal] = []
        temperatures_ref: list[Decimal] = []
        reference_unit = "F"
        for period in periods:
            raw_start = period.get("startTime")
            raw_temp = period.get("temperature")
            temp_unit = str(period.get("temperatureUnit") or "").upper() or "F"
            if raw_start in {None, ""} or raw_temp in {None, ""}:
                continue
            try:
                start_time = datetime.fromisoformat(str(raw_start).replace("Z", "+00:00"))
            except ValueError:
                continue
            if start_time.astimezone(local_timezone).date() != request.target_date:
                continue
            temperature_ref = Decimal(str(raw_temp))
            temperature_c = (
                _fahrenheit_to_celsius(temperature_ref)
                if temp_unit == "F"
                else temperature_ref
            )
            temperatures_c.append(temperature_c)
            temperatures_ref.append(temperature_ref)
            reference_unit = temp_unit
        if not temperatures_c:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_no_target_day_periods",
            )
        predicted_high_c = max(temperatures_c)
        predicted_high_ref = max(temperatures_ref)
        return OfficialForecastSnapshot(
            forecast_id=(
                f"official-forecast:weather-gov:{request.city_key}:"
                f"{request.target_date.isoformat()}:{built_at.isoformat()}"
            ),
            source_name="weather.gov",
            source_url=forecast_url,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            predicted_high_c=predicted_high_c,
            predicted_high_ref=predicted_high_ref,
            reference_unit=reference_unit,
            metadata={
                "adapter": "weather_gov_points_hourly",
                "period_count": len(temperatures_c),
            },
        )

    def _fetch_weather_gov_hk(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialForecastSnapshot:
        response = self._client.get(
            "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=en"
        )
        if response.status_code >= 400:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=f"weather_gov_hk_http_{response.status_code}",
            )
        payload = response.json()
        target_key = request.target_date.strftime("%Y%m%d")
        forecast = next(
            (
                item
                for item in payload.get("weatherForecast", [])
                if str(item.get("forecastDate")) == target_key
            ),
            None,
        )
        if forecast is None:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_hk_missing_target_date",
            )
        max_temp = forecast.get("forecastMaxtemp", {})
        if "value" not in max_temp:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_hk_missing_max_temp",
            )
        predicted_high_c = Decimal(str(max_temp["value"]))
        return OfficialForecastSnapshot(
            forecast_id=(
                f"official-forecast:weather-gov-hk:{request.city_key}:"
                f"{request.target_date.isoformat()}:{built_at.isoformat()}"
            ),
            source_name="weather.gov.hk",
            source_url="https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=en",
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            predicted_high_c=predicted_high_c,
            predicted_high_ref=predicted_high_c,
            reference_unit="C",
            metadata={
                "adapter": "weather_gov_hk_fnd",
                "forecast_weather": forecast.get("forecastWeather"),
                "update_time": payload.get("updateTime"),
            },
        )

    def _unsupported_snapshot(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        reason: str,
    ) -> OfficialForecastSnapshot:
        return OfficialForecastSnapshot(
            forecast_id=(
                f"official-forecast:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}:unsupported"
            ),
            source_name=str(request.resolution_source.source_name or "unknown"),
            source_url=request.resolution_source.url,
            status="unsupported",
            target_date=request.target_date,
            fetched_at=built_at,
            reference_unit="C",
            metadata={"reason": reason},
        )

    def _failed_snapshot(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        reason: str,
    ) -> OfficialForecastSnapshot:
        return OfficialForecastSnapshot(
            forecast_id=(
                f"official-forecast:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}:failed"
            ),
            source_name=str(request.resolution_source.source_name or "unknown"),
            source_url=request.resolution_source.url,
            status="failed",
            target_date=request.target_date,
            fetched_at=built_at,
            reference_unit="C",
            metadata={"reason": reason},
        )
