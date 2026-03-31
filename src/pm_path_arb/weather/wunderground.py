from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Protocol

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.common.time import utc_now
from pm_path_arb.weather.models import HourlyTemperaturePoint, ResolvedCity, TemperatureReference

_ARRAY_TEMPLATE = r'"{name}":(\[[^\]]*\])'


def _extract_json_arrays(text: str, field_name: str) -> list[list[object]]:
    matches = list(re.finditer(_ARRAY_TEMPLATE.format(name=re.escape(field_name)), text))
    if not matches:
        raise ExternalApiUnavailableError(f"Wunderground page is missing {field_name}")
    return [json.loads(match.group(1)) for match in matches]


def _fahrenheit_to_celsius(value: Decimal) -> Decimal:
    celsius = (value - Decimal("32")) * Decimal("5") / Decimal("9")
    return celsius.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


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

    for series_priority, field_name in enumerate(("calendarDayTemperatureMax", "temperatureMax")):
        try:
            temperatures_series = _extract_json_arrays(text, field_name)
        except ExternalApiUnavailableError:
            continue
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
                    series_priority,
                    0 if first_date >= target_iso else 1,
                    len(valid_times),
                    index,
                )
                candidates.append((score, Decimal(str(value))))
    if not candidates:
        raise ExternalApiUnavailableError(f"Wunderground forecast did not include daily high for {target_iso}")
    _, high_f = min(candidates, key=lambda item: item[0])
    return high_f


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


class TemperatureReferenceProvider(Protocol):
    def fetch_daily_high(
        self,
        *,
        city: ResolvedCity,
        target_date: date,
        source_url: str | None = None,
    ) -> TemperatureReference: ...


class WundergroundTemperatureProvider:
    def __init__(self, *, http_client: httpx.Client | None = None) -> None:
        self._client = http_client or httpx.Client(
            timeout=20.0,
            headers={"User-Agent": "Mozilla/5.0 pm-weather-bot"},
        )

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

        hourly_points = _extract_hourly_points(primary_text, target_date=target_date)
        hourly_source_url = resolved_source_url if hourly_points else None
        if not hourly_points:
            for candidate_url in self._hourly_source_candidates(
                source_url=resolved_source_url,
                city=city,
                target_date=target_date,
            ):
                if candidate_url == resolved_source_url:
                    continue
                try:
                    hourly_text = self._fetch_page_text(candidate_url)
                except Exception:
                    continue
                hourly_points = _extract_hourly_points(hourly_text, target_date=target_date)
                if hourly_points:
                    hourly_source_url = candidate_url
                    break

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

    def _fetch_page_text(self, url: str) -> str:
        response = self._client.get(url)
        response.raise_for_status()
        return response.text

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
