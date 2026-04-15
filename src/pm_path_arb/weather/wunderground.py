from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Protocol
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.common.time import utc_now
from pm_path_arb.weather.models import HourlyTemperaturePoint, ResolvedCity, TemperatureReference

_ARRAY_TEMPLATE = r'"{name}":(\[[^\]]*\])'
_SUN_API_KEY_PATTERN = r'"(?:SUN_PWS_HISTORY_API_KEY|SUN_API_KEY)":"([^"]+)"'


def _extract_json_arrays(text: str, field_name: str) -> list[list[object]]:
    matches = list(re.finditer(_ARRAY_TEMPLATE.format(name=re.escape(field_name)), text))
    if not matches:
        raise ExternalApiUnavailableError(f"Wunderground page is missing {field_name}")
    return [json.loads(match.group(1)) for match in matches]


def _fahrenheit_to_celsius(value: Decimal) -> Decimal:
    celsius = (value - Decimal("32")) * Decimal("5") / Decimal("9")
    return celsius.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def _normalize_station_code(value: object | None) -> str | None:
    if value in {None, ""}:
        return None
    normalized = "".join(ch for ch in str(value).upper() if ch.isalnum())
    return normalized or None


_HISTORICAL_STATION_CODE_OVERRIDES = {
    # WU historical.json returns internal station id instead of ICAO code.
    "ZGSZ": "45035",
}

_HISTORICAL_COUNTRY_CODE_OVERRIDES = {
    # WU URLs sometimes carry a misleading country segment; use the ICAO mapping instead.
    "RCTP": "TW",
}


def _looks_like_hourly_valid_times(values: list[object]) -> bool:
    hours = {
        str(value)[11:16]
        for value in values
        if value not in {None, ""} and "T" in str(value) and len(str(value)) >= 16
    }
    return len(hours) > 1


def _extract_daily_high_f(text: str, *, target_iso: str) -> Decimal:
    valid_times_series = _extract_json_arrays(text, "validTimeLocal")
    candidates: list[tuple[tuple[int, int, int, int], Decimal]] = []
    temperatures_series = _extract_json_arrays(text, "temperatureMax")
    for temperatures, valid_times in zip(temperatures_series, valid_times_series, strict=False):
        if not temperatures or not valid_times or _looks_like_hourly_valid_times(valid_times):
            continue
        first_date = str(valid_times[0])[:10]
        for index, (value, raw_time) in enumerate(zip(temperatures, valid_times, strict=False)):
            if value in {None, ""} or raw_time in {None, ""}:
                continue
            local_date = str(raw_time)[:10]
            if local_date != target_iso:
                continue
            score = (
                0 if first_date >= target_iso else 1,
                len(valid_times),
                index,
            )
            candidates.append((score, Decimal(str(value))))
    if not candidates:
        raise ExternalApiUnavailableError(f"Wunderground forecast did not include daily high for {target_iso}")
    _, high_f = min(candidates, key=lambda item: item[0])
    return high_f


def _extract_wunderground_api_key(text: str) -> str:
    match = re.search(_SUN_API_KEY_PATTERN, text)
    if match is None:
        raise ExternalApiUnavailableError("Wunderground page is missing SUN API key")
    return match.group(1)


def _extract_station_code(source_url: str) -> str:
    segments = [segment for segment in str(source_url or "").split("?", 1)[0].split("/") if segment]
    if not segments:
        raise ExternalApiUnavailableError("Wunderground source URL is missing station code")
    if "date" in segments:
        date_index = segments.index("date")
        if date_index > 0:
            return segments[date_index - 1].upper()
    station_code = segments[-1]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", station_code) and len(segments) >= 2:
        station_code = segments[-2]
    return station_code.upper()


def _extract_country_code(source_url: str) -> str | None:
    segments = [segment for segment in str(source_url or "").split("?", 1)[0].split("/") if segment]
    for anchor in ("daily", "hourly", "weather"):
        if anchor not in segments:
            continue
        anchor_index = segments.index(anchor)
        if anchor_index + 1 >= len(segments):
            continue
        country_code = segments[anchor_index + 1]
        if re.fullmatch(r"[A-Za-z]{2}", country_code):
            return country_code.upper()
    return None


def _best_matching_series(
    candidates: list[list[object]],
    *,
    expected_length: int,
) -> list[object] | None:
    matches = [series for series in candidates if len(series) == expected_length]
    if not matches:
        return None
    return matches[0]


def _extract_hourly_points(text: str, *, target_date: date) -> list[HourlyTemperaturePoint]:
    target_iso = target_date.isoformat()
    try:
        valid_times_series = _extract_json_arrays(text, "validTimeLocal")
        temperatures_series = _extract_json_arrays(text, "temperature")
    except ExternalApiUnavailableError:
        return []

    try:
        phrases_series = _extract_json_arrays(text, "wxPhraseShort")
    except ExternalApiUnavailableError:
        phrases_series = []
    try:
        feels_like_series = _extract_json_arrays(text, "temperatureFeelsLike")
    except ExternalApiUnavailableError:
        feels_like_series = []

    best_points: list[HourlyTemperaturePoint] = []
    best_score: tuple[int, int] | None = None
    for valid_times in valid_times_series:
        if not valid_times or not _looks_like_hourly_valid_times(valid_times):
            continue
        temperatures = _best_matching_series(temperatures_series, expected_length=len(valid_times))
        if temperatures is None:
            continue
        phrases = _best_matching_series(phrases_series, expected_length=len(valid_times))
        feels_like = _best_matching_series(feels_like_series, expected_length=len(valid_times))
        points: list[HourlyTemperaturePoint] = []
        for index, (raw_time, raw_temp) in enumerate(zip(valid_times, temperatures, strict=False)):
            if raw_time in {None, ""} or raw_temp in {None, ""}:
                continue
            local_time = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
            if local_time.date() != target_date:
                continue
            temperature_f = Decimal(str(raw_temp))
            feels_like_f = None
            if feels_like is not None and index < len(feels_like) and feels_like[index] not in {None, ""}:
                feels_like_f = Decimal(str(feels_like[index]))
            condition = None
            if phrases is not None and index < len(phrases) and phrases[index] not in {None, ""}:
                condition = str(phrases[index])
            points.append(
                HourlyTemperaturePoint(
                    local_time=local_time,
                    temperature_f=temperature_f,
                    temperature_c=_fahrenheit_to_celsius(temperature_f),
                    feels_like_f=feels_like_f,
                    feels_like_c=(
                        _fahrenheit_to_celsius(feels_like_f)
                        if feels_like_f is not None
                        else None
                    ),
                    condition=condition,
                )
            )
        score = (len(points), len(valid_times))
        if points and (best_score is None or score > best_score):
            best_points = points
            best_score = score
    return best_points


def _extract_hourly_history_points(
    text: str,
    *,
    target_date: date,
) -> list[HourlyTemperaturePoint]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExternalApiUnavailableError("Wunderground hourly history response was not valid JSON") from exc

    valid_times = payload.get("validTimeLocal")
    temperatures = payload.get("temperature")
    if not isinstance(valid_times, list) or not isinstance(temperatures, list):
        raise ExternalApiUnavailableError("Wunderground hourly history response is missing hourly arrays")

    feels_like_series = payload.get("temperatureFeelsLike")
    conditions_series = payload.get("wxPhraseLong") or payload.get("wxPhraseShort")
    points: list[HourlyTemperaturePoint] = []
    for index, (raw_time, raw_temp) in enumerate(zip(valid_times, temperatures, strict=False)):
        if raw_time in {None, ""} or raw_temp in {None, ""}:
            continue
        try:
            local_time = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
        except ValueError:
            continue
        if local_time.date() != target_date:
            continue
        temperature_f = Decimal(str(raw_temp))
        feels_like_f = None
        if (
            isinstance(feels_like_series, list)
            and index < len(feels_like_series)
            and feels_like_series[index] not in {None, ""}
        ):
            feels_like_f = Decimal(str(feels_like_series[index]))
        condition = None
        if (
            isinstance(conditions_series, list)
            and index < len(conditions_series)
            and conditions_series[index] not in {None, ""}
        ):
            condition = str(conditions_series[index])
        points.append(
            HourlyTemperaturePoint(
                local_time=local_time,
                temperature_f=temperature_f,
                temperature_c=_fahrenheit_to_celsius(temperature_f),
                feels_like_f=feels_like_f,
                feels_like_c=(
                    _fahrenheit_to_celsius(feels_like_f)
                    if feels_like_f is not None
                    else None
                ),
                condition=condition,
            )
        )
    points.sort(key=lambda item: item.local_time)
    if not points:
        raise ExternalApiUnavailableError(
            f"Wunderground hourly history did not include observations for {target_date.isoformat()}"
        )
    return points


def _extract_observation_timeseries_points(
    text: str,
    *,
    target_date: date,
    timezone_name: str,
    expected_station_code: str | None = None,
) -> list[HourlyTemperaturePoint]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExternalApiUnavailableError(
            "Wunderground observation timeseries response was not valid JSON"
        ) from exc

    observations = payload.get("observations")
    if isinstance(observations, dict):
        observations = [observations]
    if not isinstance(observations, list):
        raise ExternalApiUnavailableError(
            "Wunderground observation timeseries response is missing observations"
        )

    timezone = ZoneInfo(timezone_name)
    points: list[HourlyTemperaturePoint] = []
    normalized_expected_station_code = _normalize_station_code(expected_station_code)
    station_filtered_points = 0
    for observation in observations:
        if not isinstance(observation, dict):
            continue
        raw_temp = observation.get("temp")
        raw_valid_time = observation.get("valid_time_gmt")
        if raw_temp in {None, ""} or raw_valid_time in {None, ""}:
            continue
        try:
            local_time = datetime.fromtimestamp(int(raw_valid_time), UTC).astimezone(timezone)
        except (TypeError, ValueError, OSError):
            continue
        if local_time.date() != target_date:
            continue
        if normalized_expected_station_code is not None:
            observed_station_code = _normalize_station_code(
                observation.get("obs_id") or observation.get("key") or observation.get("stationID")
            )
            if observed_station_code != normalized_expected_station_code:
                station_filtered_points += 1
                continue
        temperature_f = Decimal(str(raw_temp))
        feels_like_f = None
        raw_feels_like = observation.get("feels_like")
        if raw_feels_like not in {None, ""}:
            feels_like_f = Decimal(str(raw_feels_like))
        condition = observation.get("wx_phrase")
        points.append(
            HourlyTemperaturePoint(
                local_time=local_time,
                temperature_f=temperature_f,
                temperature_c=_fahrenheit_to_celsius(temperature_f),
                feels_like_f=feels_like_f,
                feels_like_c=(
                    _fahrenheit_to_celsius(feels_like_f)
                    if feels_like_f is not None
                    else None
                ),
                condition=str(condition) if condition not in {None, ""} else None,
            )
        )
    points.sort(key=lambda item: item.local_time)
    if not points:
        if normalized_expected_station_code is not None and station_filtered_points > 0:
            raise ExternalApiUnavailableError(
                "Wunderground observation timeseries did not include matching station observations "
                f"for {normalized_expected_station_code}"
            )
        raise ExternalApiUnavailableError(
            f"Wunderground observation timeseries did not include observations for {target_date.isoformat()}"
        )
    return points


def _extract_site_observation_point(
    text: str,
    *,
    target_date: date,
    timezone_name: str,
    expected_station_code: str | None = None,
) -> HourlyTemperaturePoint:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ExternalApiUnavailableError(
            "Wunderground site observation response was not valid JSON"
        ) from exc

    observation = payload.get("observation")
    if not isinstance(observation, dict):
        raise ExternalApiUnavailableError(
            "Wunderground site observation response is missing observation"
        )

    raw_temp = observation.get("temp")
    raw_valid_time = observation.get("valid_time_gmt")
    if raw_temp in {None, ""} or raw_valid_time in {None, ""}:
        raise ExternalApiUnavailableError(
            "Wunderground site observation response is missing required observation fields"
        )

    normalized_expected_station_code = _normalize_station_code(expected_station_code)
    if normalized_expected_station_code is not None:
        observed_station_code = _normalize_station_code(
            observation.get("key")
            or observation.get("stationID")
            or observation.get("station_id")
            or observation.get("obs_id")
        )
        if observed_station_code != normalized_expected_station_code:
            raise ExternalApiUnavailableError(
                "Wunderground site observation did not include matching station observation "
                f"for {normalized_expected_station_code}"
            )

    timezone = ZoneInfo(timezone_name)
    try:
        local_time = datetime.fromtimestamp(int(raw_valid_time), UTC).astimezone(timezone)
    except (TypeError, ValueError, OSError) as exc:
        raise ExternalApiUnavailableError(
            "Wunderground site observation response included an invalid observation time"
        ) from exc
    if local_time.date() != target_date:
        raise ExternalApiUnavailableError(
            f"Wunderground site observation did not include observation for {target_date.isoformat()}"
        )

    temperature_f = Decimal(str(raw_temp))
    feels_like_f = None
    raw_feels_like = observation.get("feels_like")
    if raw_feels_like not in {None, ""}:
        feels_like_f = Decimal(str(raw_feels_like))
    condition = observation.get("wx_phrase")
    return HourlyTemperaturePoint(
        local_time=local_time,
        temperature_f=temperature_f,
        temperature_c=_fahrenheit_to_celsius(temperature_f),
        feels_like_f=feels_like_f,
        feels_like_c=(
            _fahrenheit_to_celsius(feels_like_f)
            if feels_like_f is not None
            else None
        ),
        condition=str(condition) if condition not in {None, ""} else None,
    )


def _is_observation_timeseries_not_yet_available(
    exc: ExternalApiUnavailableError,
    *,
    target_date: date,
) -> bool:
    message = str(exc)
    return message in {
        "Wunderground observation timeseries response is missing observations",
        f"Wunderground observation timeseries did not include observations for {target_date.isoformat()}",
    }


class TemperatureReferenceProvider(Protocol):
    def fetch_daily_high(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference: ...

    def fetch_hourly_forecast(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference: ...


@dataclass(frozen=True, slots=True)
class _WundergroundHistoryApiContext:
    api_key: str
    station_code: str
    expected_station_code: str
    country_code: str | None


class WundergroundTemperatureProvider:
    def __init__(self, *, http_client: httpx.Client | None = None) -> None:
        self._client = http_client or httpx.Client(
            timeout=20.0,
            headers={"User-Agent": "Mozilla/5.0 pm-weather-bot"},
        )
        self._context_lock = threading.RLock()
        self._history_api_context_cache: dict[str, _WundergroundHistoryApiContext] = {}

    def _resolve_history_api_context(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None,
        credentials_error_message: str,
    ) -> tuple[str, _WundergroundHistoryApiContext]:
        resolved_source_url = source_url or city.wunderground_url
        cache_key = self._history_api_context_cache_key(source_url=resolved_source_url)
        with self._context_lock:
            cached_context = self._history_api_context_cache.get(cache_key)
        if cached_context is not None:
            return resolved_source_url, cached_context

        api_key: str | None = None
        for candidate_url in self._history_source_candidates(
            source_url=resolved_source_url,
            city=city,
            target_date=target_date,
        ):
            try:
                page_text = self._fetch_page_text(candidate_url)
            except Exception:
                continue
            try:
                api_key = _extract_wunderground_api_key(page_text)
            except ExternalApiUnavailableError:
                continue
            break
        if api_key is None:
            raise ExternalApiUnavailableError(credentials_error_message)

        station_code = _extract_station_code(resolved_source_url)
        country_code = str(city.country_code or _extract_country_code(resolved_source_url) or "").strip().upper()
        if station_code in _HISTORICAL_COUNTRY_CODE_OVERRIDES:
            country_code = _HISTORICAL_COUNTRY_CODE_OVERRIDES[station_code]
        context = _WundergroundHistoryApiContext(
            api_key=api_key,
            station_code=station_code,
            expected_station_code=_HISTORICAL_STATION_CODE_OVERRIDES.get(station_code, station_code),
            country_code=country_code or None,
        )
        with self._context_lock:
            self._history_api_context_cache[cache_key] = context
        return resolved_source_url, context

    def fetch_daily_high(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference:
        resolved_source_url = source_url or city.wunderground_url
        target_iso = target_date.isoformat()
        primary_text = self._fetch_page_text(resolved_source_url)
        high_f = _extract_daily_high_f(primary_text, target_iso=target_iso)
        high_c = _fahrenheit_to_celsius(high_f)
        hourly_source_url, hourly_points = self._fetch_forecast_hourly_points(
            city=city,
            target_date=target_date,
            source_url=resolved_source_url,
            primary_text=primary_text,
        )

        hourly_high_f = max((point.temperature_f for point in hourly_points), default=None)
        hourly_high_c = (
            _fahrenheit_to_celsius(hourly_high_f)
            if hourly_high_f is not None
            else None
        )
        return TemperatureReference(
            target_date=target_date,
            source_url=resolved_source_url,
            source_unit="F",
            high_f=high_f,
            high_c=high_c,
            hourly_source_url=hourly_source_url,
            hourly_high_f=hourly_high_f,
            hourly_high_c=hourly_high_c,
            hourly_points=hourly_points,
            fetched_at=utc_now(),
        )

    def fetch_hourly_forecast(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference:
        resolved_source_url = source_url or city.wunderground_url
        primary_text = self._fetch_page_text(resolved_source_url)
        hourly_source_url, hourly_points = self._fetch_forecast_hourly_points(
            city=city,
            target_date=target_date,
            source_url=resolved_source_url,
            primary_text=primary_text,
        )
        hourly_high_f = max((point.temperature_f for point in hourly_points), default=None)
        if hourly_high_f is None:
            raise ExternalApiUnavailableError(
                f"Wunderground forecast did not include hourly temperatures for {target_date.isoformat()}"
            )
        hourly_high_c = _fahrenheit_to_celsius(hourly_high_f)
        return TemperatureReference(
            target_date=target_date,
            source_url=resolved_source_url,
            source_unit="F",
            high_f=hourly_high_f,
            high_c=hourly_high_c,
            hourly_source_url=hourly_source_url,
            hourly_high_f=hourly_high_f,
            hourly_high_c=hourly_high_c,
            hourly_points=hourly_points,
            fetched_at=utc_now(),
        )

    def fetch_hourly_history(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference:
        resolved_source_url, history_context = self._resolve_history_api_context(
            city=city,
            target_date=target_date,
            source_url=source_url,
            credentials_error_message="Wunderground history page is missing hourly history credentials",
        )
        api_url = self._hourly_history_api_url(
            station_code=history_context.station_code,
            api_key=history_context.api_key,
        )
        history_text = self._fetch_page_text(api_url)
        hourly_points = _extract_hourly_history_points(history_text, target_date=target_date)
        hourly_high_f = max(point.temperature_f for point in hourly_points)
        hourly_high_c = _fahrenheit_to_celsius(hourly_high_f)
        return TemperatureReference(
            target_date=target_date,
            source_url=resolved_source_url,
            source_unit="F",
            high_f=hourly_high_f,
            high_c=hourly_high_c,
            hourly_source_url=api_url,
            hourly_high_f=hourly_high_f,
            hourly_high_c=hourly_high_c,
            hourly_points=hourly_points,
            fetched_at=utc_now(),
        )

    def fetch_observation_timeseries(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference:
        resolved_source_url, history_context = self._resolve_history_api_context(
            city=city,
            target_date=target_date,
            source_url=source_url,
            credentials_error_message=(
                "Wunderground history page is missing observation timeseries credentials"
            ),
        )
        station_timeseries_exc: ExternalApiUnavailableError | None = None
        if history_context.country_code:
            api_url = self._station_observation_timeseries_api_url(
                station_code=history_context.station_code,
                country_code=history_context.country_code,
                api_key=history_context.api_key,
            )
            try:
                timeseries_text = self._fetch_page_text(api_url)
                hourly_points = _extract_observation_timeseries_points(
                    timeseries_text,
                    target_date=target_date,
                    timezone_name=city.timezone,
                    expected_station_code=history_context.station_code,
                )
            except ExternalApiUnavailableError as exc:
                station_timeseries_exc = exc
            except Exception as exc:
                station_timeseries_exc = ExternalApiUnavailableError(str(exc))
            else:
                hourly_high_f = max(point.temperature_f for point in hourly_points)
                hourly_high_c = _fahrenheit_to_celsius(hourly_high_f)
                return TemperatureReference(
                    target_date=target_date,
                    source_url=resolved_source_url,
                    source_unit="F",
                    high_f=hourly_high_f,
                    high_c=hourly_high_c,
                    hourly_source_url=api_url,
                    hourly_high_f=hourly_high_f,
                    hourly_high_c=hourly_high_c,
                    hourly_points=hourly_points,
                    fetched_at=utc_now(),
                )
            if (
                station_timeseries_exc is not None
                and _is_observation_timeseries_not_yet_available(
                    station_timeseries_exc,
                    target_date=target_date,
                )
            ):
                raise station_timeseries_exc

        try:
            return self.fetch_hourly_history(
                city=city,
                target_date=target_date,
                source_url=resolved_source_url,
            )
        except ExternalApiUnavailableError:
            if station_timeseries_exc is not None:
                raise station_timeseries_exc
            raise
        except Exception:
            if station_timeseries_exc is not None:
                raise station_timeseries_exc
            raise

    def fetch_site_observation(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        expected_station_code: str | None = None,
    ) -> TemperatureReference:
        resolved_source_url, history_context = self._resolve_history_api_context(
            city=city,
            target_date=target_date,
            source_url=source_url,
            credentials_error_message="Wunderground history page is missing site observation credentials",
        )
        resolved_latitude = city.latitude if latitude is None else latitude
        resolved_longitude = city.longitude if longitude is None else longitude
        if resolved_latitude is None or resolved_longitude is None:
            raise ExternalApiUnavailableError(
                "Wunderground site observation requires latitude and longitude"
            )

        api_url = self._site_observation_api_url(
            latitude=resolved_latitude,
            longitude=resolved_longitude,
            api_key=history_context.api_key,
        )
        site_text = self._fetch_page_text(api_url)
        observation_point = _extract_site_observation_point(
            site_text,
            target_date=target_date,
            timezone_name=city.timezone,
            expected_station_code=expected_station_code,
        )
        return TemperatureReference(
            target_date=target_date,
            source_url=resolved_source_url,
            source_unit="F",
            high_f=observation_point.temperature_f,
            high_c=observation_point.temperature_c,
            hourly_source_url=api_url,
            hourly_high_f=observation_point.temperature_f,
            hourly_high_c=observation_point.temperature_c,
            hourly_points=[observation_point],
            fetched_at=utc_now(),
        )

    def fetch_historical_observations(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference:
        resolved_source_url, history_context = self._resolve_history_api_context(
            city=city,
            target_date=target_date,
            source_url=source_url,
            credentials_error_message=(
                "Wunderground history page is missing historical observation credentials"
            ),
        )
        if not history_context.country_code:
            raise ExternalApiUnavailableError(
                "Wunderground history page is missing country code for historical observations"
            )

        api_url = self._station_observation_historical_api_url(
            station_code=history_context.station_code,
            country_code=history_context.country_code,
            target_date=target_date,
            api_key=history_context.api_key,
        )
        historical_text = self._fetch_page_text(api_url)
        hourly_points = _extract_observation_timeseries_points(
            historical_text,
            target_date=target_date,
            timezone_name=city.timezone,
            expected_station_code=history_context.expected_station_code,
        )
        hourly_high_f = max(point.temperature_f for point in hourly_points)
        hourly_high_c = _fahrenheit_to_celsius(hourly_high_f)
        return TemperatureReference(
            target_date=target_date,
            source_url=resolved_source_url,
            source_unit="F",
            high_f=hourly_high_f,
            high_c=hourly_high_c,
            hourly_source_url=api_url,
            hourly_high_f=hourly_high_f,
            hourly_high_c=hourly_high_c,
            hourly_points=hourly_points,
            fetched_at=utc_now(),
        )

    def _fetch_page_text(self, url: str) -> str:
        response = self._client.get(url)
        response.raise_for_status()
        return response.text

    def _fetch_forecast_hourly_points(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str,
        primary_text: str,
    ) -> tuple[str | None, list[HourlyTemperaturePoint]]:
        hourly_points = _extract_hourly_points(primary_text, target_date=target_date)
        hourly_source_url = source_url if hourly_points else None
        if hourly_points:
            return hourly_source_url, hourly_points
        for candidate_url in self._hourly_source_candidates(
            source_url=source_url,
            city=city,
            target_date=target_date,
        ):
            if candidate_url == source_url:
                continue
            try:
                hourly_text = self._fetch_page_text(candidate_url)
            except Exception:
                continue
            hourly_points = _extract_hourly_points(hourly_text, target_date=target_date)
            if hourly_points:
                return candidate_url, hourly_points
        return None, []

    @staticmethod
    def _history_api_context_cache_key(*, source_url: str) -> str:
        return str(source_url or "").strip().rstrip("/").split("/date/", 1)[0]

    @staticmethod
    def _hourly_source_candidates(
        *,
        source_url: str,
        city: ResolvedCity,
        target_date: date,
    ) -> list[str]:
        date_suffix = f"/date/{target_date.isoformat()}"
        candidates: list[str] = []
        for raw_url in (source_url, city.wunderground_url):
            normalized = str(raw_url or "").strip().rstrip("/")
            if not normalized:
                continue
            if "/hourly/" in normalized:
                candidates.append(normalized.split("/date/", 1)[0] + date_suffix)
            if "/history/daily/" in normalized:
                suffix = normalized.split("/history/daily/", 1)[1].split("/date/", 1)[0].lstrip("/")
                candidates.append(f"https://www.wunderground.com/hourly/{suffix}{date_suffix}")
            if "/weather/" in normalized:
                suffix = normalized.split("/weather/", 1)[1].split("/date/", 1)[0].lstrip("/")
                candidates.append(f"https://www.wunderground.com/hourly/{suffix}{date_suffix}")
        deduped: list[str] = []
        seen: set[str] = set()
        for url in candidates:
            if url in seen:
                continue
            seen.add(url)
            deduped.append(url)
        return deduped

    @staticmethod
    def _history_source_candidates(
        *,
        source_url: str,
        city: ResolvedCity,
        target_date: date,
    ) -> list[str]:
        candidates: list[str] = []
        for raw_url in (source_url, city.wunderground_url):
            normalized = str(raw_url or "").strip().rstrip("/")
            if not normalized:
                continue
            base_url = normalized.split("/date/", 1)[0]
            if "/history/daily/" in base_url:
                candidates.append(f"{base_url}/date/{target_date.isoformat()}")
            candidates.append(base_url)
        deduped: list[str] = []
        seen: set[str] = set()
        for url in candidates:
            if url in seen:
                continue
            seen.add(url)
            deduped.append(url)
        return deduped

    @staticmethod
    def _hourly_history_api_url(*, station_code: str, api_key: str) -> str:
        return (
            "https://api.weather.com/v3/wx/conditions/historical/hourly/1day"
            f"?icaoCode={quote(station_code)}&units=e&language=en-US&format=json&apiKey={quote(api_key)}"
        )

    @staticmethod
    def _station_observation_timeseries_api_url(
        *,
        station_code: str,
        country_code: str,
        api_key: str,
    ) -> str:
        location_id = f"{station_code.upper()}:9:{country_code.upper()}"
        return (
            "https://api.weather.com/v1/location/"
            f"{quote(location_id)}/observations/timeseries.json"
            f"?language=en-US&units=e&hours=23&apiKey={quote(api_key)}"
        )

    @staticmethod
    def _station_observation_historical_api_url(
        *,
        station_code: str,
        country_code: str,
        target_date: date,
        api_key: str,
    ) -> str:
        location_id = f"{station_code.upper()}:9:{country_code.upper()}"
        target_date_str = target_date.strftime("%Y%m%d")
        return (
            "https://api.weather.com/v1/location/"
            f"{quote(location_id)}/observations/historical.json"
            f"?apiKey={quote(api_key)}&units=e&startDate={quote(target_date_str)}&endDate={quote(target_date_str)}"
        )

    @staticmethod
    def _site_observation_api_url(
        *,
        latitude: float,
        longitude: float,
        api_key: str,
    ) -> str:
        latitude_value = format(Decimal(str(latitude)).normalize(), "f")
        longitude_value = format(Decimal(str(longitude)).normalize(), "f")
        return (
            "https://api.weather.com/v1/geocode/"
            f"{quote(latitude_value)}/{quote(longitude_value)}/observations.json"
            f"?language=en-US&units=e&apiKey={quote(api_key)}"
        )
