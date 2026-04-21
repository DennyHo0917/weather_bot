from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel

_TEMP_PATTERN = re.compile(r"\b(M?\d{2})/(M?\d{2}|//)\b")
_WIND_PATTERN = re.compile(r"\b(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?KT\b")
_CLOUD_PATTERN = re.compile(r"\b(?:FEW|SCT|BKN|OVC)\d{3}\b|\b(?:CLR|SKC|NSC|NCD|CAVOK)\b")
_TIME_PATTERN = re.compile(r"\b(\d{2})(\d{2})(\d{2})Z\b")


class ParsedMetar(TemperatureBaseModel):
    obs_time_utc: datetime | None = None
    temperature_c: float | None = None
    dewpoint_c: float | None = None
    wind_speed_mps: float | None = None
    wind_dir_deg: int | None = None
    cloud_cover_text: str | None = None


def _parse_signed_temperature(value: str) -> float:
    cleaned = value.strip().upper()
    if cleaned.startswith("M"):
        return -float(cleaned[1:])
    return float(cleaned)


def _knots_to_mps(value: str) -> float:
    return round(float(value) * 0.514444, 3)


def _parse_metar_time(raw_text: str, fallback: datetime | None) -> datetime | None:
    match = _TIME_PATTERN.search(raw_text)
    if match is None:
        return fallback
    if fallback is None:
        return None
    day = int(match.group(1))
    hour = int(match.group(2))
    minute = int(match.group(3))
    return datetime(
        year=fallback.year,
        month=fallback.month,
        day=day,
        hour=hour,
        minute=minute,
        tzinfo=UTC,
    )


def parse_metar(raw_text: str, *, fallback_obs_time_utc: datetime | None = None) -> ParsedMetar:
    temperature_c = None
    dewpoint_c = None
    wind_speed_mps = None
    wind_dir_deg = None
    cloud_cover_text = None

    temp_match = _TEMP_PATTERN.search(raw_text)
    if temp_match is not None:
        temperature_c = _parse_signed_temperature(temp_match.group(1))
        if temp_match.group(2) != "//":
            dewpoint_c = _parse_signed_temperature(temp_match.group(2))

    wind_match = _WIND_PATTERN.search(raw_text)
    if wind_match is not None:
        if wind_match.group(1) != "VRB":
            wind_dir_deg = int(wind_match.group(1))
        wind_speed_mps = _knots_to_mps(wind_match.group(2))

    cloud_tokens = [token[:3] if token[:3] in {"FEW", "SCT", "BKN", "OVC"} else token for token in _CLOUD_PATTERN.findall(raw_text)]
    if cloud_tokens:
        cloud_cover_text = " ".join(cloud_tokens)

    return ParsedMetar(
        obs_time_utc=_parse_metar_time(raw_text, fallback_obs_time_utc),
        temperature_c=temperature_c,
        dewpoint_c=dewpoint_c,
        wind_speed_mps=wind_speed_mps,
        wind_dir_deg=wind_dir_deg,
        cloud_cover_text=cloud_cover_text,
    )
