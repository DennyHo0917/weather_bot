from __future__ import annotations

import re
from typing import Any, Protocol

import httpx
from pydantic import Field

from pm_path_arb.temperature.models import ResolutionSource, TemperatureCityProfile
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.forecast.station_registry import TemperatureStationRegistry

_GENERIC_STATION_TOKENS = {
    "airport",
    "station",
    "weather",
    "official",
    "the",
}
_NON_ALNUM_PATTERN = re.compile(r"[^a-z0-9]+")
_STATIONISH_FEATURE_CODES = {"AIRP", "RSTN", "STNB", "MTR", "MFG"}


class StationAlignmentResolution(TemperatureBaseModel):
    latitude: float
    longitude: float
    contract_alignment_mode: str
    metadata: dict[str, object] = Field(default_factory=dict)


class StationGeocoder(Protocol):
    def search(
        self,
        *,
        query: str,
        country_code: str | None = None,
    ) -> list["StationGeocoderCandidate"]:
        ...


class StationGeocoderCandidate(TemperatureBaseModel):
    name: str
    latitude: float
    longitude: float
    country_code: str | None = None
    admin1: str | None = None
    admin2: str | None = None
    timezone: str | None = None
    feature_code: str | None = None


class OpenMeteoStationGeocoder:
    def __init__(
        self,
        *,
        host: str = "https://geocoding-api.open-meteo.com",
        timeout_s: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._client = http_client or httpx.Client(
            base_url=host.rstrip("/"),
            timeout=timeout_s,
            headers={"User-Agent": "pm-temperature-bot"},
        )

    def search(
        self,
        *,
        query: str,
        country_code: str | None = None,
    ) -> list[StationGeocoderCandidate]:
        params = {
            "name": query,
            "count": 8,
            "language": "en",
        }
        if country_code:
            params["countryCode"] = country_code
        response = self._client.get("/v1/search", params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            return []
        results = payload.get("results")
        if not isinstance(results, list):
            return []
        candidates: list[StationGeocoderCandidate] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            latitude = item.get("latitude")
            longitude = item.get("longitude")
            name = item.get("name")
            if latitude is None or longitude is None or not isinstance(name, str) or not name.strip():
                continue
            candidates.append(
                StationGeocoderCandidate(
                    name=name.strip(),
                    latitude=float(latitude),
                    longitude=float(longitude),
                    country_code=_optional_str(item.get("country_code")),
                    admin1=_optional_str(item.get("admin1")),
                    admin2=_optional_str(item.get("admin2")),
                    timezone=_optional_str(item.get("timezone")),
                    feature_code=_optional_str(item.get("feature_code")),
                )
            )
        return candidates


class TemperatureForecastAlignmentService:
    def __init__(
        self,
        *,
        geocoder: StationGeocoder | None = None,
        station_registry: TemperatureStationRegistry | None = None,
    ) -> None:
        self._geocoder = geocoder or OpenMeteoStationGeocoder()
        self._station_registry = station_registry or TemperatureStationRegistry()
        self._cache: dict[str, StationAlignmentResolution] = {}

    def resolve(
        self,
        *,
        city: TemperatureCityProfile,
        resolution_source: ResolutionSource | None,
    ) -> StationAlignmentResolution:
        cache_key = self._cache_key(city=city, resolution_source=resolution_source)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        resolved = self._resolve_uncached(city=city, resolution_source=resolution_source)
        self._cache[cache_key] = resolved
        return resolved

    def _resolve_uncached(
        self,
        *,
        city: TemperatureCityProfile,
        resolution_source: ResolutionSource | None,
    ) -> StationAlignmentResolution:
        if resolution_source is not None and resolution_source.latitude is not None and resolution_source.longitude is not None:
            mode = (
                "station_coordinates_aligned"
                if resolution_source.station_id or resolution_source.station_name
                else "official_station_aligned"
            )
            return StationAlignmentResolution(
                latitude=resolution_source.latitude,
                longitude=resolution_source.longitude,
                contract_alignment_mode=mode,
                metadata={"alignment_source": "resolution_contract_coordinates"},
            )

        if resolution_source is not None:
            station_id = _optional_str(resolution_source.station_id)
            if station_id:
                match = self._match_by_station_id(city=city, station_id=station_id)
                if match is not None:
                    return match
            station_name = _optional_str(resolution_source.station_name)
            if station_name:
                match = self._match_by_station_name(city=city, station_name=station_name)
                if match is not None:
                    return match

        return StationAlignmentResolution(
            latitude=city.latitude,
            longitude=city.longitude,
            contract_alignment_mode="city_coordinates_fallback",
            metadata={"alignment_source": "city_profile_coordinates"},
        )

    def _match_by_station_name(
        self,
        *,
        city: TemperatureCityProfile,
        station_name: str,
    ) -> StationAlignmentResolution | None:
        registry_match = self._station_registry.lookup_by_station_name(
            city=city,
            station_name=station_name,
        )
        if registry_match is not None:
            return StationAlignmentResolution(
                latitude=registry_match.record.latitude,
                longitude=registry_match.record.longitude,
                contract_alignment_mode="station_name_aligned",
                metadata={
                    "alignment_source": "station_registry_name",
                    "matched_name": registry_match.record.canonical_name,
                    "matched_query": station_name,
                },
            )

        queries = [f"{station_name} {city.display_name}"]
        if city.country:
            queries.append(f"{station_name} {city.country}")
        queries.append(station_name)

        station_tokens = _meaningful_tokens(station_name)
        if not station_tokens:
            return None

        for query in queries:
            try:
                candidates = self._geocoder.search(query=query, country_code=city.country_code)
            except Exception:
                return None
            for candidate in candidates:
                if not _candidate_matches_station_name(candidate=candidate, station_tokens=station_tokens):
                    continue
                if not _candidate_matches_city_context(candidate=candidate, city=city):
                    continue
                return StationAlignmentResolution(
                    latitude=candidate.latitude,
                    longitude=candidate.longitude,
                    contract_alignment_mode="station_name_aligned",
                    metadata={
                        "alignment_source": "station_name_geocoder",
                        "matched_query": query,
                        "matched_name": candidate.name,
                        "matched_feature_code": candidate.feature_code,
                    },
                )
        return None

    def _match_by_station_id(
        self,
        *,
        city: TemperatureCityProfile,
        station_id: str,
    ) -> StationAlignmentResolution | None:
        registry_match = self._station_registry.lookup_by_station_id(
            city=city,
            station_id=station_id,
        )
        if registry_match is not None:
            return StationAlignmentResolution(
                latitude=registry_match.record.latitude,
                longitude=registry_match.record.longitude,
                contract_alignment_mode="station_id_aligned",
                metadata={
                    "alignment_source": "station_registry_id",
                    "matched_name": registry_match.record.canonical_name,
                    "matched_query": station_id,
                },
            )

        queries = [station_id, f"{station_id} {city.display_name}"]
        normalized_station_id = _normalize_text(station_id)
        compact_station_id = _compact_station_id(station_id)
        for query in queries:
            try:
                candidates = self._geocoder.search(query=query, country_code=city.country_code)
            except Exception:
                return None
            for candidate in candidates:
                candidate_text = _normalize_text(
                    " ".join(part for part in [candidate.name, candidate.admin1, candidate.admin2] if part)
                )
                if normalized_station_id not in candidate_text and not (
                    _looks_like_station_code(compact_station_id)
                    and _candidate_is_stationish(candidate)
                ):
                    continue
                if not _candidate_matches_city_context(candidate=candidate, city=city):
                    continue
                return StationAlignmentResolution(
                    latitude=candidate.latitude,
                    longitude=candidate.longitude,
                    contract_alignment_mode="station_id_aligned",
                    metadata={
                        "alignment_source": "station_id_geocoder",
                        "matched_query": query,
                        "matched_name": candidate.name,
                        "matched_feature_code": candidate.feature_code,
                    },
                )
        return None

    @staticmethod
    def _cache_key(
        *,
        city: TemperatureCityProfile,
        resolution_source: ResolutionSource | None,
    ) -> str:
        if resolution_source is None:
            return f"{city.city_key}:city_only"
        return "|".join(
            [
                city.city_key,
                resolution_source.source_name,
                resolution_source.station_id or "",
                resolution_source.station_name or "",
                resolution_source.url or "",
                "" if resolution_source.latitude is None else str(resolution_source.latitude),
                "" if resolution_source.longitude is None else str(resolution_source.longitude),
            ]
        )


def _candidate_matches_station_name(
    *,
    candidate: StationGeocoderCandidate,
    station_tokens: set[str],
) -> bool:
    candidate_text = _normalize_text(
        " ".join(
            part
            for part in [candidate.name, candidate.admin1, candidate.admin2, candidate.feature_code]
            if part
        )
    )
    return all(token in candidate_text for token in station_tokens)


def _candidate_is_stationish(candidate: StationGeocoderCandidate) -> bool:
    feature_code = str(candidate.feature_code or "").upper()
    if feature_code in _STATIONISH_FEATURE_CODES:
        return True
    normalized_name = _normalize_text(candidate.name)
    return "airport" in normalized_name or "station" in normalized_name


def _candidate_matches_city_context(
    *,
    candidate: StationGeocoderCandidate,
    city: TemperatureCityProfile,
) -> bool:
    if candidate.timezone and candidate.timezone == city.timezone:
        return True
    if city.country_code and candidate.country_code and city.country_code == candidate.country_code:
        return True
    city_text = _normalize_text(" ".join(part for part in [city.display_name, city.admin1, city.country] if part))
    candidate_text = _normalize_text(" ".join(part for part in [candidate.name, candidate.admin1, candidate.admin2] if part))
    city_tokens = _meaningful_tokens(city.display_name)
    return bool(city_tokens) and any(token in candidate_text for token in city_tokens) or city_text == candidate_text


def _meaningful_tokens(value: str) -> set[str]:
    return {
        token
        for token in _normalize_text(value).split()
        if token and token not in _GENERIC_STATION_TOKENS
    }


def _normalize_text(value: str) -> str:
    lowered = value.casefold()
    normalized = _NON_ALNUM_PATTERN.sub(" ", lowered)
    return " ".join(part for part in normalized.split() if part)


def _compact_station_id(value: str) -> str:
    return "".join(ch for ch in value.upper() if ch.isalnum())


def _looks_like_station_code(value: str) -> bool:
    if len(value) < 3 or len(value) > 12:
        return False
    if value.isdigit():
        return len(value) >= 5
    return any(ch.isalpha() for ch in value)


def _optional_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
