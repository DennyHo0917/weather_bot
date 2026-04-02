from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import urlparse

from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.types import TemperatureMetric

_URL_PATTERN = re.compile(r"https?://[^\s)<>\"]+", re.IGNORECASE)
_COORDINATE_PATTERN = re.compile(r"(-?\d{1,2}(?:\.\d+)?),\s*(-?\d{1,3}(?:\.\d+)?)")
_STATION_ID_PATTERN = re.compile(
    r"\bstation(?:\s+id)?\s*[:#]?\s*([A-Z0-9_-]{3,16})\b",
    re.IGNORECASE,
)
_STATION_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:according to|per|from|at|using)\s+(?:the\s+)?"
        r"([A-Za-z0-9 .'/()-]{3,80}?)\s+(?:weather\s+)?station\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:according to|per|from|at|using)\s+(?:the\s+)?"
        r"([A-Za-z0-9 .'/()-]{3,80}?)\s+airport\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b([A-Z][A-Za-z0-9 .'/()-]{2,80}?)\s+(?:weather\s+)?station\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b([A-Z][A-Za-z0-9 .'/()-]{2,80}?)\s+airport\b",
        re.IGNORECASE,
    ),
)
_SOURCE_HINTS: tuple[tuple[str, str], ...] = (
    ("wunderground", "wunderground.com"),
    ("weather underground", "wunderground.com"),
    ("open-meteo", "open-meteo.com"),
    ("accuweather", "accuweather.com"),
    ("openweather", "openweather.org"),
    ("met office", "metoffice.gov.uk"),
    ("national weather service", "weather.gov"),
    ("noaa", "noaa.gov"),
)


class TemperatureResolutionContractParser:
    def build_resolution_source(
        self,
        *,
        timezone: str,
        metric: TemperatureMetric,
        text_candidates: Iterable[Any],
    ) -> ResolutionSource | None:
        texts = [text for text in (_normalize_text(item) for item in text_candidates) if text]
        if not texts:
            return None

        combined_text = " | ".join(texts)
        url = _extract_url(texts)
        station_id = _extract_station_id(combined_text)
        station_name = _extract_station_name(combined_text)
        source_name = _extract_source_name(combined_text, url=url)
        latitude, longitude = _extract_coordinates(url or combined_text)

        if not source_name:
            return None
        if url is None and station_name is None and station_id is None and latitude is None:
            return None

        metadata: dict[str, Any] = {
            "parse_status": "parsed",
            "raw_texts": texts,
        }
        if url is not None:
            hostname = _hostname_from_url(url)
            if hostname is not None:
                metadata["source_hostname"] = hostname
        if station_name is not None:
            metadata["station_name_source"] = "text"
        if station_id is not None:
            metadata["station_id_source"] = "text"
        if latitude is not None and longitude is not None:
            metadata["coordinate_source"] = "text_or_url"

        return ResolutionSource(
            source_name=source_name,
            timezone=timezone,
            metric=metric,
            station_id=station_id,
            station_name=station_name,
            url=url,
            latitude=latitude,
            longitude=longitude,
            metadata=metadata,
        )


def _normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, (list, tuple, set)):
        joined = " ".join(str(item).strip() for item in value if str(item).strip())
        return joined or None
    if isinstance(value, dict):
        joined = " ".join(
            str(item).strip()
            for item in value.values()
            if item is not None and str(item).strip()
        )
        return joined or None
    rendered = str(value).strip()
    return rendered or None


def _extract_url(texts: list[str]) -> str | None:
    for text in texts:
        match = _URL_PATTERN.search(text)
        if match is not None:
            return match.group(0).rstrip(").,;")
    return None


def _hostname_from_url(url: str) -> str | None:
    hostname = urlparse(url).hostname
    if hostname is None:
        return None
    normalized = hostname.casefold()
    if normalized.startswith("www."):
        normalized = normalized[4:]
    return normalized or None


def _extract_source_name(text: str, *, url: str | None) -> str | None:
    hostname = _hostname_from_url(url) if url is not None else None
    if hostname is not None:
        return hostname
    lowered = text.casefold()
    for needle, canonical in _SOURCE_HINTS:
        if needle in lowered:
            return canonical
    if "official station" in lowered or "weather station" in lowered or "airport" in lowered:
        return "official_station"
    return None


def _extract_station_id(text: str) -> str | None:
    match = _STATION_ID_PATTERN.search(text)
    if match is None:
        return None
    return match.group(1).upper()


def _extract_station_name(text: str) -> str | None:
    for pattern in _STATION_NAME_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        value = match.group(1).strip(" ,.;:-")
        value = re.sub(r"^(?:the|official)\s+", "", value, flags=re.IGNORECASE)
        if value:
            return value
    return None


def _extract_coordinates(text: str | None) -> tuple[float | None, float | None]:
    if text is None:
        return None, None
    match = _COORDINATE_PATTERN.search(text)
    if match is None:
        return None, None
    latitude = float(match.group(1))
    longitude = float(match.group(2))
    if latitude < -90 or latitude > 90 or longitude < -180 or longitude > 180:
        return None, None
    return latitude, longitude
