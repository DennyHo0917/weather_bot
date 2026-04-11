from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.weather.models import CityResolutionResult, ResolvedCity

_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FEATURE_PRIORITY = {
    "PPLC": 5,
    "PPLA": 4,
    "PPLA2": 3,
    "PPLA3": 2,
    "PPL": 1,
}
_CITY_ALIASES: dict[str, dict[str, object]] = {
    "helsinki": {
        "query_name": "Helsingfors",
        "market_terms": ("helsinki", "helsingfors"),
        "country_code": "FI",
        "timezone": "Europe/Helsinki",
    },
    "hk": {
        "query_name": "Hong Kong",
        "market_terms": ("hong kong", "hk"),
        "country_code": None,
        "timezone": "Asia/Hong_Kong",
    },
    "nyc": {
        "query_name": "New York City",
        "market_terms": ("new york", "nyc"),
        "country_code": "US",
        "timezone": "America/New_York",
    },
    "sao paulo": {
        "query_name": "São Paulo",
        "market_terms": ("sao paulo", "são paulo"),
        "country_code": "BR",
        "timezone": "America/Sao_Paulo",
    },
}


def _normalize_name(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _safe_population(item: dict[str, Any]) -> int:
    value = item.get("population")
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _feature_rank(item: dict[str, Any]) -> int:
    return _FEATURE_PRIORITY.get(str(item.get("feature_code") or "").upper(), 0)


def _format_coordinate(value: float) -> str:
    return f"{value:.5f}".rstrip("0").rstrip(".")


class FileCityResolutionCache:
    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    def load(self) -> dict[str, CityResolutionResult]:
        if not self._path.exists():
            return {}
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return {}
        results: dict[str, CityResolutionResult] = {}
        for key, value in payload.items():
            if isinstance(value, dict):
                results[key] = CityResolutionResult.model_validate(value)
        return results

    def save(self, payload: dict[str, CityResolutionResult]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            key: value.model_dump(mode="json")
            for key, value in payload.items()
        }
        self._path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


class CityResolutionService:
    def __init__(
        self,
        *,
        cache: FileCityResolutionCache,
        http_client: httpx.Client | None = None,
        logger=None,
    ) -> None:
        self._cache = cache
        self._http = http_client or httpx.Client(timeout=20.0, headers={"User-Agent": "pm-weather-bot"})
        self._logger = logger

    def resolve_many(self, requested_names: list[str]) -> list[CityResolutionResult]:
        return [self.resolve(name) for name in requested_names]

    def resolve(self, requested_name: str) -> CityResolutionResult:
        normalized = _normalize_name(requested_name)
        if not normalized:
            return CityResolutionResult(
                requested_name=requested_name,
                status="invalid",
                warnings=["empty_city_name"],
            )
        alias = _CITY_ALIASES.get(normalized)
        cache = self._cache.load()
        cached = cache.get(normalized)
        if cached is not None and (alias is None or cached.status == "resolved"):
            return cached
        result = self._resolve_uncached(requested_name)
        if result.status != "error":
            cache[normalized] = result
            self._cache.save(cache)
        return result

    def _resolve_uncached(self, requested_name: str) -> CityResolutionResult:
        normalized_requested = _normalize_name(requested_name)
        alias = _CITY_ALIASES.get(normalized_requested)
        query_name = str(alias.get("query_name")) if alias is not None else requested_name
        try:
            response = self._http.get(
                _GEOCODING_URL,
                params={
                    "name": query_name,
                    "count": 5,
                    "language": "en",
                    "format": "json",
                },
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            if self._logger is not None:
                self._logger.warning("city resolution failed", extra={"city": requested_name, "error": str(exc)})
            return CityResolutionResult(
                requested_name=requested_name,
                status="error",
                warnings=[f"{type(exc).__name__}: {exc}"],
            )

        candidates = payload.get("results") or []
        if not isinstance(candidates, list):
            raise ExternalApiUnavailableError("unexpected geocoding payload")
        match_terms = {
            _normalize_name(query_name),
            _normalize_name(requested_name),
        }
        if alias is not None:
            match_terms.update(_normalize_name(str(term)) for term in tuple(alias.get("market_terms") or ()) if term)
        exact = [
            item
            for item in candidates
            if isinstance(item, dict) and _normalize_name(str(item.get("name") or "")) in match_terms
        ]
        pool = exact or [
            item
            for item in candidates
            if isinstance(item, dict)
            and any(term and term in _normalize_name(str(item.get("name") or "")) for term in match_terms)
        ]
        if alias is not None:
            pool = [item for item in pool if self._matches_alias_constraints(item, alias)] or pool
        if not pool:
            return CityResolutionResult(
                requested_name=requested_name,
                status="not_found",
                warnings=["city_not_found"],
            )

        ranked = sorted(pool, key=lambda item: (_safe_population(item), _feature_rank(item)), reverse=True)
        chosen = ranked[0]
        if len(ranked) > 1 and not self._is_confident_unique(ranked[0], ranked[1]):
            return CityResolutionResult(
                requested_name=requested_name,
                status="ambiguous",
                warnings=["ambiguous_city"],
            )

        display_parts = [str(chosen.get("name") or requested_name)]
        if chosen.get("admin1"):
            display_parts.append(str(chosen["admin1"]))
        if chosen.get("country"):
            display_parts.append(str(chosen["country"]))
        latitude = float(chosen["latitude"])
        longitude = float(chosen["longitude"])
        url = f"https://www.wunderground.com/weather/{_format_coordinate(latitude)},{_format_coordinate(longitude)}"
        city = ResolvedCity(
            city_key=requested_name.strip(),
            requested_name=requested_name.strip(),
            display_name=", ".join(display_parts),
            timezone=str(chosen["timezone"]),
            latitude=latitude,
            longitude=longitude,
            country_code=str(chosen.get("country_code")) if chosen.get("country_code") else None,
            country=str(chosen.get("country")) if chosen.get("country") else None,
            admin1=str(chosen.get("admin1")) if chosen.get("admin1") else None,
            reference_unit="F" if str(chosen.get("country_code") or "").upper() == "US" else "C",
            wunderground_url=url,
            market_terms=tuple(
                term
                for term in {
                    _normalize_name(str(chosen.get("name") or requested_name)),
                    _normalize_name(requested_name),
                    *(() if alias is None else tuple(alias.get("market_terms") or ())),
                }
                if term
            ),
        )
        return CityResolutionResult(
            requested_name=requested_name,
            status="resolved",
            city=city,
        )

    @staticmethod
    def _is_confident_unique(first: dict[str, Any], second: dict[str, Any]) -> bool:
        first_population = _safe_population(first)
        second_population = _safe_population(second)
        if first_population > 0 and second_population == 0:
            return True
        if first_population > 0 and second_population > 0:
            if first_population >= second_population * 5:
                return True
            if first_population == second_population:
                return _feature_rank(first) >= 4 and _feature_rank(second) <= 1
            return False
        return _feature_rank(first) >= 4 and _feature_rank(second) <= 1

    @staticmethod
    def _matches_alias_constraints(item: dict[str, Any], alias: dict[str, object]) -> bool:
        expected_country = alias.get("country_code")
        expected_timezone = alias.get("timezone")
        if expected_country is not None and str(item.get("country_code") or "").upper() != str(expected_country).upper():
            return False
        if expected_timezone is not None and str(item.get("timezone") or "") != str(expected_timezone):
            return False
        return True
