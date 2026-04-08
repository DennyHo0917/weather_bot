from __future__ import annotations

import re
from typing import Any, Iterable
from urllib.parse import parse_qs, urlparse

from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.types import TemperatureMetric

_URL_PATTERN = re.compile(r"https?://[^\s)<>\"]+", re.IGNORECASE)
_COORDINATE_PATTERN = re.compile(r"(-?\d{1,2}(?:\.\d+)?),\s*(-?\d{1,3}(?:\.\d+)?)")
_STATION_ID_PATTERN = re.compile(
    r"\bstation(?:\s+id)?\s*[:#]?\s*([A-Z0-9_-]{3,16})\b",
    re.IGNORECASE,
)
_LABELED_CODE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(?:icao|metar)\s*(?:station|code|id)?\s*[:#]?\s*([A-Z]{4})\b", re.IGNORECASE),
        "icao_text",
    ),
    (
        re.compile(r"\b(?:iata|airport\s+code)\s*[:#]?\s*([A-Z]{3})\b", re.IGNORECASE),
        "iata_text",
    ),
    (
        re.compile(r"\b(?:wmo|synop)\s*(?:station|code|id)?\s*[:#]?\s*([A-Z0-9]{5,12})\b", re.IGNORECASE),
        "wmo_text",
    ),
)
_PAREN_CODE_PATTERN = re.compile(r"\(([A-Z0-9]{3,12})\)")
_STATION_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"recorded\s+at\s+(?:the\s+)?([A-Za-z0-9 .'/()-]{3,80}?)\s+(?:weather\s+)?station\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"forecast\s+for\s+(?:the\s+)?([A-Za-z0-9 .'/()-]{3,80}?)\s+(?:weather\s+)?station\b",
        re.IGNORECASE,
    ),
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
        station_id, station_id_source = _extract_station_id(combined_text, url=url)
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
            metadata["station_id_source"] = station_id_source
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


def _extract_station_id(text: str, *, url: str | None) -> tuple[str | None, str | None]:
    for pattern, source in _LABELED_CODE_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            return match.group(1).upper(), source

    if url is not None:
        url_station_id = _extract_station_id_from_url(url)
        if url_station_id is not None:
            return url_station_id, "url_segment"

    match = _STATION_ID_PATTERN.search(text)
    if match is not None:
        candidate = match.group(1).strip()
        if candidate and (candidate.upper() == candidate or any(char.isdigit() for char in candidate)):
            return candidate.upper(), "station_id_text"

    for match in _PAREN_CODE_PATTERN.finditer(text):
        candidate = match.group(1).upper()
        if _looks_like_station_id(candidate, allow_numeric=False):
            return candidate, "parenthetical_code"

    return None, None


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


def _extract_station_id_from_url(url: str) -> str | None:
    parsed = urlparse(url)
    preferred_keys = ("site", "stid", "station", "stationid", "icao", "iata", "wmo")
    query_params = parse_qs(parsed.query)
    for key in preferred_keys:
        for value in query_params.get(key, []):
            candidate = value.strip().upper()
            if _looks_like_station_id(candidate, allow_numeric=True):
                return candidate
    for segment in reversed([part for part in parsed.path.split("/") if part]):
        candidate = segment.strip().upper()
        if _looks_like_station_id(candidate, allow_numeric=True):
            return candidate
    for values in query_params.values():
        for value in values:
            candidate = value.strip().upper()
            if _looks_like_station_id(candidate, allow_numeric=True):
                return candidate
    return None


def _looks_like_station_id(value: str, *, allow_numeric: bool) -> bool:
    cleaned = "".join(ch for ch in value if ch.isalnum())
    if len(cleaned) < 3 or len(cleaned) > 12:
        return False
    if cleaned.isdigit():
        return allow_numeric and len(cleaned) >= 5
    return any(ch.isalpha() for ch in cleaned)
