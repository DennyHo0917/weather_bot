from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.models.forecasts import OfficialForecastSnapshot, OfficialObservationSnapshot
from pm_path_arb.weather.models import ResolvedCity
from pm_path_arb.weather.wunderground import WundergroundTemperatureProvider

_WUNDERGROUND_HOSTS = {"wunderground.com"}
_WEATHER_GOV_HOSTS = {"weather.gov", "noaa.gov"}
_WEATHER_GOV_HK_HOSTS = {"weather.gov.hk"}
_SAME_DAY_FORECAST_START_HOUR = 1
_WUNDERGROUND_DAILY_HOURLY_MISMATCH_THRESHOLD_F = Decimal("2")
_WUNDERGROUND_DAILY_HIGH_MISSING_PREFIX = "Wunderground forecast did not include daily high for "


def _fahrenheit_to_celsius(value_f: Decimal) -> Decimal:
    return ((value_f - Decimal("32")) * Decimal("5")) / Decimal("9")


def _celsius_to_fahrenheit(value_c: Decimal) -> Decimal:
    value_f = (value_c * Decimal("9")) / Decimal("5") + Decimal("32")
    return value_f.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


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


def _is_wunderground_daily_high_missing(exc: ExternalApiUnavailableError, *, target_date: date) -> bool:
    return str(exc) == f"{_WUNDERGROUND_DAILY_HIGH_MISSING_PREFIX}{target_date.isoformat()}"


def _wunderground_hourly_peak_metadata(
    reference,
    *,
    timezone_name: str,
    target_date: date,
) -> dict[str, str]:
    timezone = ZoneInfo(timezone_name)
    peak_point = None
    peak_local_time = None
    for point in getattr(reference, "hourly_points", ()) or ():
        local_time = getattr(point, "local_time", None)
        temperature_c = getattr(point, "temperature_c", None)
        if local_time is None or temperature_c is None:
            continue
        if local_time.tzinfo is None:
            local_time = local_time.replace(tzinfo=timezone)
        else:
            local_time = local_time.astimezone(timezone)
        if local_time.date() != target_date:
            continue
        if peak_point is None or temperature_c > peak_point.temperature_c or (
            temperature_c == peak_point.temperature_c
            and peak_local_time is not None
            and local_time < peak_local_time
        ):
            peak_point = point
            peak_local_time = local_time
    if peak_point is None or peak_local_time is None:
        return {}
    return {
        "predicted_peak_at": peak_local_time.isoformat(),
        "predicted_peak_local_time": peak_local_time.strftime("%H:%M"),
        "predicted_peak_c": str(peak_point.temperature_c),
        "predicted_peak_f": str(peak_point.temperature_f),
    }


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
        official_observation: OfficialObservationSnapshot | None = None,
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
            return self._fetch_wunderground(
                request=request,
                built_at=built_at,
                official_observation=official_observation,
            )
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
        official_observation: OfficialObservationSnapshot | None,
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
        local_today = built_at.astimezone(ZoneInfo(request.timezone)).date()
        same_local_day = request.target_date == local_today
        try:
            reference = self._wunderground_provider.fetch_daily_high(
                city=city,
                target_date=request.target_date,
                source_url=request.resolution_source.url,
            )
        except ExternalApiUnavailableError as exc:
            if _is_wunderground_daily_high_missing(exc, target_date=request.target_date):
                return self._fetch_wunderground_hourly_fallback(
                    request=request,
                    built_at=built_at,
                    city=city,
                    same_local_day=same_local_day,
                    official_observation=official_observation,
                    daily_high_reason=str(exc),
                )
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
        mismatch_reason = None
        if reference.hourly_high_f is not None:
            mismatch_reason = _wunderground_daily_hourly_mismatch_reason(
                daily_high_f=reference.high_f,
                hourly_high_f=reference.hourly_high_f,
            )
        predicted_high_c = reference.high_c
        predicted_high_f = reference.high_f
        derivation_mode = "daily_high"
        extra_metadata: dict[str, str | None] | None = _wunderground_hourly_peak_metadata(
            reference,
            timezone_name=request.timezone,
            target_date=request.target_date,
        ) or None
        observed_high_c = self._observed_high_c(official_observation)
        observed_high_f = self._observed_high_f(official_observation)
        if same_local_day and observed_high_c is not None and observed_high_f is not None:
            if observed_high_c > predicted_high_c or observed_high_f > predicted_high_f:
                predicted_high_c = max(predicted_high_c, observed_high_c)
                predicted_high_f = max(predicted_high_f, observed_high_f)
                derivation_mode = "daily_high_plus_observed"
                extra_metadata = {
                    **(extra_metadata or {}),
                    "observed_high_c": str(observed_high_c),
                    "observed_high_f": str(observed_high_f),
                }
        if mismatch_reason is not None:
            extra_metadata = dict(extra_metadata or {})
            extra_metadata["daily_hourly_mismatch_reason"] = mismatch_reason
        return self._build_wunderground_snapshot(
            request=request,
            built_at=built_at,
            predicted_high_c=predicted_high_c,
            predicted_high_f=predicted_high_f,
            source_url=reference.source_url,
            hourly_source_url=reference.hourly_source_url,
            hourly_high_f=reference.hourly_high_f,
            hourly_high_c=reference.hourly_high_c,
            derivation_mode=derivation_mode,
            extra_metadata=extra_metadata,
        )

    def _fetch_wunderground_hourly_fallback(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        city: ResolvedCity,
        same_local_day: bool,
        official_observation: OfficialObservationSnapshot | None,
        daily_high_reason: str,
    ) -> OfficialForecastSnapshot:
        hourly_reference = None
        hourly_error: str | None = None
        try:
            hourly_reference = self._wunderground_provider.fetch_hourly_forecast(
                city=city,
                target_date=request.target_date,
                source_url=request.resolution_source.url,
            )
        except ExternalApiUnavailableError as exc:
            hourly_error = str(exc)
        except Exception as exc:
            hourly_error = str(exc)

        observed_high_c = self._observed_high_c(official_observation)
        observed_high_f = self._observed_high_f(official_observation)
        predicted_high_c = None
        predicted_high_f = None
        source_url = request.resolution_source.url
        hourly_source_url = None
        hourly_high_f = None
        hourly_high_c = None
        derivation_mode = "hourly_full_day"

        if hourly_reference is not None:
            predicted_high_c = hourly_reference.high_c
            predicted_high_f = hourly_reference.high_f
            source_url = hourly_reference.hourly_source_url or hourly_reference.source_url
            hourly_source_url = hourly_reference.hourly_source_url
            hourly_high_f = hourly_reference.hourly_high_f
            hourly_high_c = hourly_reference.hourly_high_c
            if same_local_day:
                derivation_mode = "remaining_hourly_only"

        if observed_high_c is not None and observed_high_f is not None:
            if predicted_high_c is None or predicted_high_f is None:
                predicted_high_c = observed_high_c
                predicted_high_f = observed_high_f
                derivation_mode = "observed_only"
                source_url = official_observation.source_url or source_url
            else:
                predicted_high_c = max(predicted_high_c, observed_high_c)
                predicted_high_f = max(predicted_high_f, observed_high_f)
                derivation_mode = "observed_plus_remaining_hourly"

        if predicted_high_c is None or predicted_high_f is None:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=hourly_error or daily_high_reason,
            )

        metadata: dict[str, str | None] = {
            "daily_high_reason": daily_high_reason,
        }
        if hourly_reference is not None:
            metadata.update(
                _wunderground_hourly_peak_metadata(
                    hourly_reference,
                    timezone_name=request.timezone,
                    target_date=request.target_date,
                )
            )
        if hourly_error is not None:
            metadata["hourly_fallback_error"] = hourly_error
        if observed_high_c is not None:
            metadata["observed_high_c"] = str(observed_high_c)
        if observed_high_f is not None:
            metadata["observed_high_f"] = str(observed_high_f)
        return self._build_wunderground_snapshot(
            request=request,
            built_at=built_at,
            predicted_high_c=predicted_high_c,
            predicted_high_f=predicted_high_f,
            source_url=source_url,
            hourly_source_url=hourly_source_url,
            hourly_high_f=hourly_high_f,
            hourly_high_c=hourly_high_c,
            derivation_mode=derivation_mode,
            extra_metadata=metadata,
        )

    def _build_wunderground_snapshot(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        predicted_high_c: Decimal,
        predicted_high_f: Decimal,
        source_url: str | None,
        hourly_source_url: str | None,
        hourly_high_f: Decimal | None,
        hourly_high_c: Decimal | None,
        derivation_mode: str,
        extra_metadata: dict[str, str | None] | None = None,
    ) -> OfficialForecastSnapshot:
        metadata: dict[str, str | None] = {
            "adapter": "wunderground",
            "derivation_mode": derivation_mode,
            "hourly_source_url": hourly_source_url,
            "hourly_high_f": None if hourly_high_f is None else str(hourly_high_f),
            "hourly_high_c": None if hourly_high_c is None else str(hourly_high_c),
        }
        if extra_metadata is not None:
            metadata.update(extra_metadata)
        return OfficialForecastSnapshot(
            forecast_id=(
                f"official-forecast:wunderground:{request.city_key}:"
                f"{request.target_date.isoformat()}:{built_at.isoformat()}"
            ),
            source_name="wunderground.com",
            source_url=source_url,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            predicted_high_c=predicted_high_c,
            predicted_high_ref=predicted_high_f,
            reference_unit="F",
            metadata=metadata,
        )

    @staticmethod
    def _observed_high_c(official_observation: OfficialObservationSnapshot | None) -> Decimal | None:
        if (
            official_observation is None
            or official_observation.status != "success"
            or official_observation.observed_high_c is None
        ):
            return None
        return official_observation.observed_high_c

    @classmethod
    def _observed_high_f(cls, official_observation: OfficialObservationSnapshot | None) -> Decimal | None:
        observed_high_c = cls._observed_high_c(official_observation)
        if observed_high_c is None:
            return None
        return _celsius_to_fahrenheit(observed_high_c)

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
        peak_local_time: datetime | None = None
        peak_temperature_c: Decimal | None = None
        peak_temperature_ref: Decimal | None = None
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
            local_start_time = start_time.astimezone(local_timezone)
            if local_start_time.date() != request.target_date:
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
            if (
                peak_temperature_c is None
                or temperature_c > peak_temperature_c
                or (
                    temperature_c == peak_temperature_c
                    and peak_local_time is not None
                    and local_start_time < peak_local_time
                )
            ):
                peak_local_time = local_start_time
                peak_temperature_c = temperature_c
                peak_temperature_ref = temperature_ref
        if not temperatures_c:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_no_target_day_periods",
            )
        predicted_high_c = max(temperatures_c)
        predicted_high_ref = max(temperatures_ref)
        metadata: dict[str, str | int | None] = {
            "adapter": "weather_gov_points_hourly",
            "period_count": len(temperatures_c),
        }
        if peak_local_time is not None and peak_temperature_c is not None:
            metadata.update(
                {
                    "predicted_peak_at": peak_local_time.isoformat(),
                    "predicted_peak_local_time": peak_local_time.strftime("%H:%M"),
                    "predicted_peak_c": str(peak_temperature_c),
                    "predicted_peak_ref": None
                    if peak_temperature_ref is None
                    else str(peak_temperature_ref),
                }
            )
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
            metadata=metadata,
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
