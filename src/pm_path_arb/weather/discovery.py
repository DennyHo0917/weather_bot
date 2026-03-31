from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from zoneinfo import ZoneInfo

from pm_path_arb.common.time import utc_now
from pm_path_arb.infra.polymarket.parsing import parse_datetime, parse_decimal, parse_json_list_field
from pm_path_arb.weather.models import ResolvedCity, TemperatureBucket, WeatherMarketSpec

_TEMPERATURE_HINTS = ("temperature", "high temperature", "highest temperature", "forecast high", "wunderground")
_UNIT_F_VALUE = re.compile(r"-?\d+(?:\.\d+)?\s*(?:°\s*)?f\b", re.IGNORECASE)
_UNIT_C_VALUE = re.compile(r"-?\d+(?:\.\d+)?\s*(?:°\s*)?c\b", re.IGNORECASE)
_UNIT_F_WORD = re.compile(r"\bfahrenheit\b", re.IGNORECASE)
_UNIT_C_WORD = re.compile(r"\bcelsius\b", re.IGNORECASE)
_EXPLICIT_RANGE = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*(?:°\s*)?c(?:elsius)?\s*(?:to|-|through|and)\s*(-?\d+(?:\.\d+)?)\s*(?:°\s*)?c?",
    re.IGNORECASE,
)
_EXPLICIT_VALUE = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*(?:°\s*)?c(?:elsius)?\b",
    re.IGNORECASE,
)
_INTEGER_RANGE = re.compile(r"\b(-?\d+)\s*(?:to|-|through|and)\s*(-?\d+)\b", re.IGNORECASE)
_OPEN_HIGH = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*(?:°\s*)?(?:c|f)(?:elsius|ahrenheit)?\s*(?:or\s+)?higher\b",
    re.IGNORECASE,
)
_OPEN_LOW = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*(?:°\s*)?(?:c|f)(?:elsius|ahrenheit)?\s*(?:or\s+)?(?:lower|below)\b",
    re.IGNORECASE,
)


def _normalize_text(value: object) -> str:
    return str(value or "").strip().lower()


def _event_payload(market_payload: dict[str, object]) -> dict[str, object]:
    events = market_payload.get("events")
    if isinstance(events, list):
        for event in events:
            if isinstance(event, dict):
                return event
    return {}


def _market_local_date(payload: dict[str, object], timezone_name: str):
    event = _event_payload(payload)
    end_date = parse_datetime(payload.get("endDate")) or parse_datetime(event.get("endDate"))
    if end_date is None:
        return None
    return end_date.astimezone(ZoneInfo(timezone_name)).date()


def _market_text(payload: dict[str, object]) -> str:
    event = _event_payload(payload)
    values = [
        payload.get("question"),
        payload.get("description"),
        payload.get("slug"),
        payload.get("resolutionSource"),
        event.get("title"),
        event.get("description"),
        event.get("slug"),
        event.get("resolutionSource"),
    ]
    return " ".join(_normalize_text(value) for value in values if value not in {None, ""})


def _infer_market_unit(payload: dict[str, object]) -> str:
    question = _normalize_text(payload.get("question"))
    text = " ".join(value for value in (question, _market_text(payload)) if value)
    if _UNIT_C_VALUE.search(question):
        return "C"
    if _UNIT_F_VALUE.search(question):
        return "F"
    if _UNIT_C_WORD.search(text):
        return "C"
    if _UNIT_F_WORD.search(text):
        return "F"
    return "C"


def _extract_token_ids(payload: dict[str, object]) -> list[str]:
    return [str(item) for item in parse_json_list_field(payload.get("clobTokenIds"))]


def _extract_outcomes(payload: dict[str, object]) -> list[str]:
    return [str(item) for item in parse_json_list_field(payload.get("outcomes"))]


def _resolve_yes_token(payload: dict[str, object]) -> tuple[str | None, str | None]:
    token_ids = _extract_token_ids(payload)
    if not token_ids:
        return None, None
    outcomes = [_normalize_text(item) for item in _extract_outcomes(payload)]
    if not outcomes:
        return token_ids[0], token_ids[1] if len(token_ids) > 1 else None
    for idx, outcome in enumerate(outcomes):
        if outcome == "yes" and idx < len(token_ids):
            opposite_idx = 1 - idx if len(token_ids) > 1 else None
            return token_ids[idx], token_ids[opposite_idx] if opposite_idx is not None else None
    return token_ids[0], token_ids[1] if len(token_ids) > 1 else None


def _extract_bounds(payload: dict[str, object]) -> tuple[Decimal | None, Decimal | None]:
    lower = None
    upper = None
    for key in ("lowerBound", "lower_bound", "lowerBoundC", "lower_bound_c"):
        if payload.get(key) not in {None, ""}:
            lower = parse_decimal(payload.get(key))
            break
    for key in ("upperBound", "upper_bound", "upperBoundC", "upper_bound_c"):
        if payload.get(key) not in {None, ""}:
            upper = parse_decimal(payload.get(key))
            break
    return lower, upper


def _bucket_values_from_text(question: str) -> tuple[int, ...]:
    explicit_range = _EXPLICIT_RANGE.search(question)
    if explicit_range is not None:
        start = int(Decimal(explicit_range.group(1)).to_integral_value(rounding=ROUND_FLOOR))
        end = int(Decimal(explicit_range.group(2)).to_integral_value(rounding=ROUND_CEILING))
        low, high = sorted((start, end))
        return tuple(range(low, high + 1))
    explicit_values = [int(Decimal(match).to_integral_value(rounding=ROUND_FLOOR)) for match in _EXPLICIT_VALUE.findall(question)]
    if explicit_values:
        return tuple(sorted(set(explicit_values)))
    integer_range = _INTEGER_RANGE.search(question)
    if integer_range is not None:
        low, high = sorted((int(integer_range.group(1)), int(integer_range.group(2))))
        return tuple(range(low, high + 1))
    return ()


def _bucket_values_from_bounds(lower: Decimal | None, upper: Decimal | None) -> tuple[int, ...]:
    if lower is None and upper is None:
        return ()
    if lower is None:
        rounded = int(upper.to_integral_value(rounding=ROUND_FLOOR))
        return (rounded,)
    if upper is None:
        rounded = int(lower.to_integral_value(rounding=ROUND_FLOOR))
        return (rounded,)
    low = int(lower.to_integral_value(rounding=ROUND_FLOOR))
    high = int(upper.to_integral_value(rounding=ROUND_CEILING))
    if high < low:
        low, high = high, low
    return tuple(range(low, high + 1))


def _open_bounds_from_text(question: str) -> tuple[Decimal | None, Decimal | None]:
    open_high = _OPEN_HIGH.search(question)
    if open_high is not None:
        return Decimal(open_high.group(1)), None
    open_low = _OPEN_LOW.search(question)
    if open_low is not None:
        return None, Decimal(open_low.group(1))
    return None, None


class WeatherMarketDiscoveryService:
    def __init__(
        self,
        *,
        gamma_client,
        market_page_size: int = 200,
        market_max_pages: int = 5,
        logger=None,
    ) -> None:
        self._gamma_client = gamma_client
        self._market_page_size = market_page_size
        self._market_max_pages = market_max_pages
        self._logger = logger

    def discover(self, *, cities: list[ResolvedCity], as_of: datetime | None = None) -> list[WeatherMarketSpec]:
        now = as_of or utc_now()
        grouped: dict[tuple[str, str], list[TemperatureBucket]] = defaultdict(list)
        group_meta: dict[tuple[str, str], dict[str, object]] = {}

        for city in cities:
            for market_payload in self._iter_city_markets(city=city):
                bucket = self._match_bucket_for_city(city=city, payload=market_payload, as_of=now)
                if bucket is None:
                    continue
                event = _event_payload(market_payload)
                group_key = str(event.get("id") or event.get("slug") or market_payload.get("conditionId") or city.city_key)
                key = (city.city_key, group_key)
                if bucket.condition_id not in {existing.condition_id for existing in grouped[key]}:
                    grouped[key].append(bucket)
                group_meta[key] = {
                    "city": city,
                    "event_id": str(event.get("id")) if event.get("id") is not None else None,
                    "event_slug": str(event.get("slug")) if event.get("slug") is not None else None,
                    "event_title": str(event.get("title")) if event.get("title") is not None else None,
                    "unit": _infer_market_unit(market_payload),
                    "description": str(market_payload.get("description") or event.get("description") or ""),
                    "resolution_source": str(
                        market_payload.get("resolutionSource") or event.get("resolutionSource") or ""
                    )
                    or None,
                    "source_url": str(
                        market_payload.get("resolutionSource") or event.get("resolutionSource") or ""
                    )
                    or None,
                    "target_date": _market_local_date(market_payload, city.timezone),
                }

        chosen_by_city: dict[str, WeatherMarketSpec] = {}
        for key, buckets in grouped.items():
            meta = group_meta[key]
            city: ResolvedCity = meta["city"]  # type: ignore[assignment]
            spec = WeatherMarketSpec(
                city_key=city.city_key,
                display_name=city.display_name,
                timezone=city.timezone,
                target_date=meta["target_date"],
                event_id=meta["event_id"],
                event_slug=meta["event_slug"],
                event_title=meta["event_title"],
                description=meta["description"] or None,
                resolution_source=meta["resolution_source"],
                source_url=meta["source_url"],
                unit=str(meta["unit"] or "C"),
                buckets=sorted(buckets, key=lambda item: min(item.bucket_values)),
                warnings=[],
            )
            existing = chosen_by_city.get(city.city_key)
            if existing is None or len(spec.buckets) > len(existing.buckets):
                chosen_by_city[city.city_key] = spec
        return sorted(chosen_by_city.values(), key=lambda item: item.city_key.casefold())

    def _iter_city_markets(self, *, city: ResolvedCity) -> list[dict[str, object]]:
        if hasattr(self._gamma_client, "public_search"):
            return self._search_city_markets(city=city)
        return self._iter_active_markets()

    def _search_city_markets(self, *, city: ResolvedCity) -> list[dict[str, object]]:
        deduped: dict[str, dict[str, object]] = {}
        for query in self._search_queries(city):
            payload = self._gamma_client.public_search(
                query=query,
                events_status="active",
                limit_per_type=max(self._market_page_size, 25),
                page=1,
                keep_closed_markets=0,
                search_tags=False,
                search_profiles=False,
                optimized=False,
            )
            for event in payload.get("events") or []:
                if not isinstance(event, dict):
                    continue
                for market in event.get("markets") or []:
                    if not isinstance(market, dict):
                        continue
                    candidate = dict(market)
                    candidate["events"] = [event]
                    key = str(candidate.get("conditionId") or candidate.get("id") or "")
                    if key:
                        deduped[key] = candidate
        return list(deduped.values())

    @staticmethod
    def _search_queries(city: ResolvedCity) -> list[str]:
        terms = {
            str(city.requested_name).strip(),
            str(city.display_name).split(",")[0].strip(),
            *(term.strip() for term in city.market_terms),
        }
        return [
            term
            for term in sorted({term for term in terms if term}, key=lambda item: (-len(item), item.casefold()))
        ]

    def _iter_active_markets(self) -> list[dict[str, object]]:
        payloads: list[dict[str, object]] = []
        for page in range(max(self._market_max_pages, 1)):
            offset = page * self._market_page_size
            batch = self._gamma_client.list_markets(
                limit=self._market_page_size,
                offset=offset,
                active_only=True,
                closed=False,
            )
            payloads.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < self._market_page_size:
                break
        deduped: dict[str, dict[str, object]] = {}
        for payload in payloads:
            key = str(payload.get("conditionId") or payload.get("id") or "")
            if key:
                deduped[key] = payload
        return list(deduped.values())

    def _match_bucket_for_city(
        self,
        *,
        city: ResolvedCity,
        payload: dict[str, object],
        as_of: datetime,
    ) -> TemperatureBucket | None:
        local_today = as_of.astimezone(ZoneInfo(city.timezone)).date()
        if _market_local_date(payload, city.timezone) != local_today:
            return None

        text = _market_text(payload)
        if not any(term in text for term in city.market_terms):
            return None
        if not any(hint in text for hint in _TEMPERATURE_HINTS):
            return None

        yes_token_id, opposite_token_id = _resolve_yes_token(payload)
        if yes_token_id is None:
            return None

        question = str(payload.get("question") or "")
        lower_bound, upper_bound = _extract_bounds(payload)
        if lower_bound is None and upper_bound is None:
            lower_bound, upper_bound = _open_bounds_from_text(question)
        bucket_values = _bucket_values_from_text(question) or _bucket_values_from_bounds(lower_bound, upper_bound)
        if not bucket_values:
            return None

        return TemperatureBucket(
            condition_id=str(payload.get("conditionId")),
            token_id=yes_token_id,
            opposite_token_id=opposite_token_id,
            market_id=str(payload.get("id")) if payload.get("id") is not None else None,
            market_slug=str(payload.get("slug")) if payload.get("slug") is not None else None,
            question=question,
            bucket_values=bucket_values,
            lower_bound_c=lower_bound,
            upper_bound_c=upper_bound,
            best_bid=parse_decimal(payload.get("bestBid")) if payload.get("bestBid") not in {None, ""} else None,
            best_ask=parse_decimal(payload.get("bestAsk")) if payload.get("bestAsk") not in {None, ""} else None,
            active=bool(payload.get("active", False)),
            closed=bool(payload.get("closed", False)),
        )
