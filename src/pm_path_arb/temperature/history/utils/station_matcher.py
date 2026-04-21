from __future__ import annotations

import csv
import json
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Iterable

from pm_path_arb.temperature.forecast.station_registry import _STATION_REGISTRY
from pm_path_arb.temperature.history.models.schema import HistoryMarketInput, StationMappingRecord


def _normalized(value: str | None) -> str:
    raw = "" if value is None else str(value)
    folded = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    return " ".join(folded.casefold().split())


@dataclass(frozen=True, slots=True)
class _OverrideRecord:
    city: str
    station_name: str
    icao: str | None = None
    iata: str | None = None
    lat: float | None = None
    lon: float | None = None
    timezone: str | None = None
    country: str | None = None
    notes: str | None = None


class StationMatcher:
    def __init__(self, *, manual_overrides_path: str | Path | None = None) -> None:
        self._manual_overrides = self._load_overrides(manual_overrides_path)

    def match_markets(self, markets: Iterable[HistoryMarketInput]) -> list[StationMappingRecord]:
        return [self.match_market(market) for market in markets]

    def match_market(self, market: HistoryMarketInput) -> StationMappingRecord:
        override = self._manual_override_for(market)
        if override is not None:
            return StationMappingRecord(
                polymarket_city=market.city,
                settlement_station_name=override.station_name,
                icao=override.icao or market.icao,
                iata=override.iata or market.iata,
                lat=override.lat if override.lat is not None else market.lat,
                lon=override.lon if override.lon is not None else market.lon,
                timezone=override.timezone or market.timezone,
                country=override.country or market.country,
                notes=override.notes or market.notes,
                matched_by="manual_override",
                match_confidence=1.0,
            )

        if market.icao:
            for record in _STATION_REGISTRY:
                if market.icao in record.station_ids:
                    return StationMappingRecord(
                        polymarket_city=market.city,
                        settlement_station_name=record.canonical_name,
                        icao=market.icao,
                        iata=_iata_from_station_ids(record.station_ids),
                        lat=market.lat if market.lat is not None else record.latitude,
                        lon=market.lon if market.lon is not None else record.longitude,
                        timezone=market.timezone,
                        country=market.country or _country_from_registry(record.country_codes),
                        notes=market.notes,
                        matched_by="icao",
                        match_confidence=1.0,
                    )

        candidate = self._best_registry_candidate(market)
        candidate_icao = None if candidate is None else _icao_from_station_ids(candidate.station_ids)
        candidate_iata = None if candidate is None else _iata_from_station_ids(candidate.station_ids)
        candidate_country = None if candidate is None else _country_from_registry(candidate.country_codes)
        return StationMappingRecord(
            polymarket_city=market.city,
            settlement_station_name=candidate.canonical_name if candidate is not None else market.station_name,
            icao=market.icao or candidate_icao,
            iata=market.iata or candidate_iata,
            lat=market.lat if market.lat is not None else (candidate.latitude if candidate is not None else None),
            lon=market.lon if market.lon is not None else (candidate.longitude if candidate is not None else None),
            timezone=market.timezone,
            country=market.country or candidate_country,
            notes=market.notes,
            matched_by="fuzzy" if candidate is not None else "input_only",
            match_confidence=_station_similarity(market, candidate) if candidate is not None else 0.0,
            match_status="matched" if candidate is not None or market.icao else "needs_review",
        )

    def _manual_override_for(self, market: HistoryMarketInput) -> _OverrideRecord | None:
        city_key = _normalized(market.city)
        station_key = _normalized(market.station_name)
        return self._manual_overrides.get((city_key, station_key))

    def _best_registry_candidate(self, market: HistoryMarketInput):
        market_city = _normalized(market.city)
        market_station = _normalized(market.station_name)
        candidates = []
        for record in _STATION_REGISTRY:
            if market_city and market_city not in {_normalized(name) for name in record.city_names}:
                continue
            candidates.append((SequenceMatcher(None, market_station, _normalized(record.canonical_name)).ratio(), record))
            for alias in record.aliases:
                candidates.append((SequenceMatcher(None, market_station, _normalized(alias)).ratio(), record))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    @staticmethod
    def _load_overrides(path: str | Path | None) -> dict[tuple[str, str], _OverrideRecord]:
        if path is None:
            return {}
        override_path = Path(path)
        if not override_path.exists():
            return {}
        if override_path.suffix.lower() == ".json":
            payload = json.loads(override_path.read_text(encoding="utf-8"))
            rows = payload if isinstance(payload, list) else []
        else:
            with override_path.open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))

        overrides: dict[tuple[str, str], _OverrideRecord] = {}
        for row in rows:
            city = str(row.get("city") or row.get("polymarket_city") or "").strip()
            station_name = str(row.get("station_name") or row.get("settlement_station_name") or "").strip()
            if not city or not station_name:
                continue
            overrides[(_normalized(city), _normalized(station_name))] = _OverrideRecord(
                city=city,
                station_name=station_name,
                icao=str(row.get("icao") or "").strip().upper() or None,
                iata=str(row.get("iata") or "").strip().upper() or None,
                lat=float(row["lat"]) if row.get("lat") not in {None, ""} else None,
                lon=float(row["lon"]) if row.get("lon") not in {None, ""} else None,
                timezone=str(row.get("timezone") or "").strip() or None,
                country=str(row.get("country") or "").strip() or None,
                notes=str(row.get("notes") or "").strip() or None,
            )
        return overrides


def _icao_from_station_ids(station_ids: tuple[str, ...]) -> str | None:
    for value in station_ids:
        if len(value) == 4 and value.isalpha():
            return value
    return None


def _iata_from_station_ids(station_ids: tuple[str, ...]) -> str | None:
    for value in station_ids:
        if len(value) == 3 and value.isalpha():
            return value
    return None


def _country_from_registry(country_codes: tuple[str, ...]) -> str | None:
    return country_codes[0] if country_codes else None


def _station_similarity(market: HistoryMarketInput, record) -> float:
    if record is None:
        return 0.0
    return round(SequenceMatcher(None, _normalized(market.station_name), _normalized(record.canonical_name)).ratio(), 4)
