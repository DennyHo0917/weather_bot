from __future__ import annotations

from functools import lru_cache
import re
from datetime import date
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.infra.polymarket.parsing import parse_datetime, parse_decimal, parse_json_list_field
from pm_path_arb.temperature.catalog.eligibility import (
    MarketRejectionReason,
    MarketRejectionRecord,
    TemperatureMarketEligibilityService,
)
from pm_path_arb.temperature.catalog.normalization import TemperatureBucketLabelParser
from pm_path_arb.temperature.catalog.resolution import TemperatureResolutionContractParser
from pm_path_arb.temperature.models.common import ResolutionSource, TemperatureBaseModel
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.types import TemperatureMarketState, TemperatureMetric

_CITY_INFERENCE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bhighest temperature in (?P<city>.+?) on\b", re.IGNORECASE),
    re.compile(r"\bhigh temperature in (?P<city>.+?) on\b", re.IGNORECASE),
    re.compile(r"\bforecast high in (?P<city>.+?) on\b", re.IGNORECASE),
    re.compile(r"\blowest temperature in (?P<city>.+?) on\b", re.IGNORECASE),
    re.compile(r"\blow temperature in (?P<city>.+?) on\b", re.IGNORECASE),
    re.compile(r"\bforecast low in (?P<city>.+?) on\b", re.IGNORECASE),
    re.compile(r"\btemperature in (?P<city>.+?) on\b", re.IGNORECASE),
)
_HIGH_TEMPERATURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bhighest temperature\b", re.IGNORECASE),
    re.compile(r"\bhigh temperature\b", re.IGNORECASE),
    re.compile(r"\bforecast high\b", re.IGNORECASE),
    re.compile(r"\bdaily high\b", re.IGNORECASE),
    re.compile(r"\bmaximum temperature\b", re.IGNORECASE),
    re.compile(r"\bmax temperature\b", re.IGNORECASE),
)
_LOW_TEMPERATURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\blowest temperature\b", re.IGNORECASE),
    re.compile(r"\blow temperature\b", re.IGNORECASE),
    re.compile(r"\bforecast low\b", re.IGNORECASE),
    re.compile(r"\bdaily low\b", re.IGNORECASE),
    re.compile(r"\bminimum temperature\b", re.IGNORECASE),
    re.compile(r"\bmin temperature\b", re.IGNORECASE),
)
_HIGH_TEMPERATURE_SLUG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|-)highest-temperature(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)high-temperature(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)forecast-high(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)maximum-temperature(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)max-temperature(?:-|$)", re.IGNORECASE),
)
_LOW_TEMPERATURE_SLUG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|-)lowest-temperature(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)low-temperature(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)forecast-low(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)minimum-temperature(?:-|$)", re.IGNORECASE),
    re.compile(r"(?:^|-)min-temperature(?:-|$)", re.IGNORECASE),
)
_SLUG_CITY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?P<city>[a-z0-9-]+?)-(?:high|highest|low|lowest)(?:-temperature)?-", re.IGNORECASE),
    re.compile(r"^(?P<city>[a-z0-9-]+?)-(?:forecast-high|forecast-low)-", re.IGNORECASE),
    re.compile(r"^(?P<city>[a-z0-9-]+?)-(?:maximum|min(?:imum)?)(?:-temperature)?-", re.IGNORECASE),
    re.compile(
        r"^(?:highest|high|lowest|low)(?:-temperature)?-in-(?P<city>[a-z0-9-]+?)-on-",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:forecast-high|forecast-low)-in-(?P<city>[a-z0-9-]+?)-on-", re.IGNORECASE),
    re.compile(r"^(?:maximum|min(?:imum)?)(?:-temperature)?-in-(?P<city>[a-z0-9-]+?)-on-", re.IGNORECASE),
)
_TEMPERATURE_KEYWORDS = (
    "temperature",
    "highest temperature",
    "high temperature",
    "forecast high",
    "lowest temperature",
    "low temperature",
    "forecast low",
    "maximum temperature",
    "minimum temperature",
)
_GLOBAL_TEMPERATURE_SEARCH_QUERIES = (
    "highest temperature",
    "temperature in",
    "temperature",
    "weather",
)
_CITY_PUBLIC_SEARCH_QUERY_OVERRIDES: dict[str, tuple[str, ...]] = {
    "nyc": ("New York City", "NYC"),
}


class TemperatureEventSearchSource(Protocol):
    def public_search(
        self,
        *,
        query: str,
        events_status: str = "active",
        limit_per_type: int = 25,
        page: int = 1,
        keep_closed_markets: int = 0,
        search_tags: bool = False,
        search_profiles: bool = False,
        optimized: bool = False,
    ) -> dict[str, Any]:
        ...

    def list_events(
        self,
        *,
        active_only: bool = True,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        ...


class CatalogCityContext(TemperatureBaseModel):
    city_key: str
    display_name: str
    timezone: str
    search_terms: tuple[str, ...] = Field(default_factory=tuple)

    def queries(self) -> list[str]:
        base_terms = [self.display_name, *self.search_terms]
        deduped: list[str] = []
        seen: set[str] = set()
        for term in base_terms:
            normalized = term.strip()
            if not normalized:
                continue
            key = normalized.casefold()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(normalized)
        return deduped


class CatalogSnapshot(TemperatureBaseModel):
    city_key: str
    eligible_events: list[TemperatureMarketEvent] = Field(default_factory=list)
    rejected_events: list[MarketRejectionRecord] = Field(default_factory=list)


class TemperatureMarketCatalogService:
    def __init__(
        self,
        *,
        search_source: TemperatureEventSearchSource | None = None,
        bucket_parser: TemperatureBucketLabelParser | None = None,
        eligibility_service: TemperatureMarketEligibilityService | None = None,
        resolution_parser: TemperatureResolutionContractParser | None = None,
    ) -> None:
        self._search_source = search_source
        self._bucket_parser = bucket_parser or TemperatureBucketLabelParser()
        self._eligibility_service = eligibility_service or TemperatureMarketEligibilityService()
        self._resolution_parser = resolution_parser or TemperatureResolutionContractParser()

    def scan_active_event_payloads(
        self,
        *,
        page_size: int = 200,
        max_pages: int = 5,
    ) -> list[dict[str, Any]]:
        if self._search_source is None:
            raise ConfigurationError("search_source is required for live catalog discovery")

        deduped_events: dict[str, dict[str, Any]] = {}

        search_results = self._scan_active_event_payloads_via_public_search(
            page_size=page_size,
            max_pages=max_pages,
        )
        for event_payload in search_results:
            event_key = str(event_payload.get("id") or event_payload.get("slug") or "")
            if not event_key:
                continue
            deduped_events[event_key] = event_payload

        for event_payload in self._scan_active_event_payloads_via_city_public_search(
            page_size=page_size,
        ):
            event_key = str(event_payload.get("id") or event_payload.get("slug") or "")
            if not event_key:
                continue
            deduped_events[event_key] = event_payload

        list_events = getattr(self._search_source, "list_events", None)
        if not callable(list_events):
            if deduped_events:
                return list(deduped_events.values())
            raise ConfigurationError("search_source does not support global event listing")
        for event_payload in self._scan_active_event_payloads_via_list_events(
            page_size=page_size,
            max_pages=max_pages,
        ):
            event_key = str(event_payload.get("id") or event_payload.get("slug") or "")
            if not event_key:
                continue
            deduped_events[event_key] = event_payload
        return list(deduped_events.values())

    def _scan_active_event_payloads_via_public_search(
        self,
        *,
        page_size: int,
        max_pages: int,
    ) -> list[dict[str, Any]]:
        public_search = getattr(self._search_source, "public_search", None)
        if not callable(public_search):
            return []

        deduped_events: dict[str, dict[str, Any]] = {}
        limit_per_type = max(10, min(page_size, 100))
        for query in _GLOBAL_TEMPERATURE_SEARCH_QUERIES:
            for page in range(1, max_pages + 1):
                payload = public_search(
                    query=query,
                    events_status="active",
                    limit_per_type=limit_per_type,
                    page=page,
                    keep_closed_markets=0,
                    search_tags=False,
                    search_profiles=False,
                    optimized=False,
                )
                if not isinstance(payload, dict):
                    raise TypeError("global public-search listing must return an object payload")
                events = payload.get("events") or []
                if not isinstance(events, list):
                    raise TypeError("global public-search payload must expose an events list")
                if not events:
                    break
                for event_payload in events:
                    if not isinstance(event_payload, dict):
                        continue
                    if not self._looks_like_temperature_event(event_payload):
                        continue
                    event_key = str(event_payload.get("id") or event_payload.get("slug") or "")
                    if not event_key:
                        continue
                    if event_key in deduped_events:
                        continue
                    deduped_events[event_key] = self._enrich_event_payload(event_payload)
                if len(events) < limit_per_type:
                    break
        return list(deduped_events.values())

    def _scan_active_event_payloads_via_city_public_search(
        self,
        *,
        page_size: int,
    ) -> list[dict[str, Any]]:
        public_search = getattr(self._search_source, "public_search", None)
        if not callable(public_search):
            return []

        deduped_events: dict[str, dict[str, Any]] = {}
        # City-specific searches are precise enough that one page is sufficient
        # and materially broadens discovery beyond the ranked generic queries.
        limit_per_type = max(10, min(page_size, 25))
        for query in _supplemental_global_temperature_city_queries():
            payload = public_search(
                query=query,
                events_status="active",
                limit_per_type=limit_per_type,
                page=1,
                keep_closed_markets=0,
                search_tags=False,
                search_profiles=False,
                optimized=False,
            )
            if not isinstance(payload, dict):
                raise TypeError("city public-search listing must return an object payload")
            events = payload.get("events") or []
            if not isinstance(events, list):
                raise TypeError("city public-search payload must expose an events list")
            for event_payload in events:
                if not isinstance(event_payload, dict):
                    continue
                if not self._looks_like_temperature_event(event_payload):
                    continue
                event_key = str(event_payload.get("id") or event_payload.get("slug") or "")
                if not event_key:
                    continue
                if event_key in deduped_events:
                    continue
                deduped_events[event_key] = self._enrich_event_payload(event_payload)
        return list(deduped_events.values())

    def _scan_active_event_payloads_via_list_events(
        self,
        *,
        page_size: int,
        max_pages: int,
    ) -> list[dict[str, Any]]:
        list_events = getattr(self._search_source, "list_events", None)
        if not callable(list_events):
            return []

        deduped_events: dict[str, dict[str, Any]] = {}
        for page_index in range(max_pages):
            offset = page_index * page_size
            payload = list_events(
                active_only=True,
                limit=page_size,
                offset=offset,
            )
            if not isinstance(payload, list):
                raise TypeError("global event listing must return a list payload")
            if not payload:
                break
            for event_payload in payload:
                if not isinstance(event_payload, dict):
                    continue
                if not self._looks_like_temperature_event(event_payload):
                    continue
                event_key = str(event_payload.get("id") or event_payload.get("slug") or "")
                if not event_key:
                    continue
                deduped_events[event_key] = self._enrich_event_payload(event_payload)
            if len(payload) < page_size:
                break
        return list(deduped_events.values())

    def infer_city_name(self, event_payload: dict[str, Any]) -> str | None:
        for raw_value in (
            event_payload.get("title"),
            event_payload.get("question"),
            event_payload.get("description"),
        ):
            text = str(raw_value or "").strip()
            if not text:
                continue
            for pattern in _CITY_INFERENCE_PATTERNS:
                match = pattern.search(text)
                if match is None:
                    continue
                city = _clean_city_name(match.group("city"))
                if city:
                    return city
        slug = str(event_payload.get("slug") or "").strip()
        if slug:
            for pattern in _SLUG_CITY_PATTERNS:
                match = pattern.search(slug)
                if match is None:
                    continue
                city = _clean_city_name(match.group("city").replace("-", " "))
                if city:
                    return city
        return None

    def discover_city_events(
        self,
        city: CatalogCityContext,
        *,
        limit_per_type: int = 25,
    ) -> CatalogSnapshot:
        if self._search_source is None:
            raise ConfigurationError("search_source is required for live catalog discovery")
        deduped_events: dict[str, dict[str, Any]] = {}
        for query in city.queries():
            payload = self._search_source.public_search(
                query=query,
                events_status="active",
                limit_per_type=limit_per_type,
                page=1,
                keep_closed_markets=0,
                search_tags=False,
                search_profiles=False,
                optimized=False,
            )
            for event in payload.get("events") or []:
                if not isinstance(event, dict):
                    continue
                event_key = str(event.get("id") or event.get("slug") or "")
                if event_key:
                    deduped_events[event_key] = self._enrich_event_payload(event)
        return self.discover_from_event_payloads(city, deduped_events.values())

    def supports_global_scan(self) -> bool:
        if self._search_source is None:
            return False
        return callable(getattr(self._search_source, "list_events", None))

    def discover_from_event_payloads(
        self,
        city: CatalogCityContext,
        event_payloads: list[dict[str, Any]] | Any,
    ) -> CatalogSnapshot:
        snapshot = CatalogSnapshot(city_key=city.city_key)
        for event_payload in event_payloads:
            if not isinstance(event_payload, dict):
                continue
            normalized = self._normalize_event(city, event_payload)
            if isinstance(normalized, MarketRejectionRecord):
                snapshot.rejected_events.append(normalized)
                continue
            decision = self._eligibility_service.evaluate(normalized)
            if decision.eligible:
                eligible_event = normalized.model_copy(update={"state": TemperatureMarketState.ELIGIBLE})
                snapshot.eligible_events.append(eligible_event)
            else:
                snapshot.rejected_events.append(
                    MarketRejectionRecord(
                        market_event_id=normalized.market_event_id,
                        city_key=normalized.city_key,
                        reason=decision.reason or MarketRejectionReason.INVALID_STATE,
                        details=decision.details or "eligibility rejected",
                    )
                )
        return snapshot

    def refresh_event(
        self,
        event: TemperatureMarketEvent,
    ) -> TemperatureMarketEvent | None:
        if self._search_source is None:
            return None
        detail_getter = getattr(self._search_source, "get_event", None)
        if not callable(detail_getter):
            return None
        try:
            payload = detail_getter(event.event_id)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        normalized = self._normalize_event(
            CatalogCityContext(
                city_key=event.city_key,
                display_name=event.display_name,
                timezone=event.timezone,
            ),
            payload,
        )
        if isinstance(normalized, MarketRejectionRecord):
            return None
        return normalized.model_copy(
            update={
                "state": event.state,
                "discovered_at": event.discovered_at,
                "updated_at": event.updated_at,
            }
        )

    def _normalize_event(
        self,
        city: CatalogCityContext,
        event_payload: dict[str, Any],
    ) -> TemperatureMarketEvent | MarketRejectionRecord:
        event_id = str(event_payload.get("id") or event_payload.get("slug") or "")
        title = str(event_payload.get("title") or event_payload.get("question") or city.display_name)
        metric = _infer_temperature_metric(event_payload)
        if metric is None:
            return MarketRejectionRecord(
                market_event_id=f"{city.city_key}:{event_id or title.casefold().replace(' ', '-')}",
                city_key=city.city_key,
                reason=MarketRejectionReason.WRONG_METRIC,
                details="temperature market must explicitly resolve on a daily high or daily low metric",
            )
        markets = event_payload.get("markets") or []
        if not isinstance(markets, list) or not markets:
            return MarketRejectionRecord(
                market_event_id=f"{city.city_key}:{event_id or 'unknown'}",
                city_key=city.city_key,
                reason=MarketRejectionReason.NO_BUCKETS,
                details="gamma event payload did not contain any market outcomes",
            )

        normalized_buckets: list[TemperatureBucketMarket] = []
        target_date = self._infer_target_date(event_payload, city.timezone)
        resolution_source = self._resolution_parser.build_resolution_source(
            timezone=city.timezone,
            metric=metric,
            text_candidates=(
                event_payload.get("resolutionSource"),
                event_payload.get("resolution_source"),
                event_payload.get("description"),
                event_payload.get("rules"),
                event_payload.get("title"),
                event_payload.get("question"),
            ),
        )
        if resolution_source is None:
            return MarketRejectionRecord(
                market_event_id=f"{city.city_key}:{event_id or 'unknown'}",
                city_key=city.city_key,
                reason=MarketRejectionReason.UNPARSEABLE_RESOLUTION_SOURCE,
                details="could not parse a resolution contract from event payload",
            )

        for market_payload in markets:
            if not isinstance(market_payload, dict):
                continue
            raw_label = str(market_payload.get("question") or market_payload.get("title") or "").strip()
            if not raw_label:
                continue
            try:
                parsed = self._bucket_parser.parse(raw_label)
            except ConfigurationError:
                continue

            yes_token_id, no_token_id = self._resolve_binary_token_ids(market_payload)
            if yes_token_id is None:
                continue
            best_bid = _parse_optional_decimal(market_payload.get("bestBid"))
            best_ask = _parse_optional_decimal(market_payload.get("bestAsk"))
            normalized_buckets.append(
                TemperatureBucketMarket(
                    bucket_market_id=str(
                        market_payload.get("id")
                        or market_payload.get("conditionId")
                        or f"{event_id}:{yes_token_id}"
                    ),
                    token_id=yes_token_id,
                    yes_token_id=yes_token_id,
                    no_token_id=no_token_id,
                    condition_id=str(
                        market_payload.get("conditionId") or market_payload.get("id") or yes_token_id
                    ),
                    raw_label=parsed.raw_label,
                    bucket_label=parsed.normalized_label,
                    bucket_shape=parsed.bucket_shape,
                    reference_unit=parsed.reference_unit,
                    lower_bound_ref=parsed.lower_bound_ref,
                    upper_bound_ref=parsed.upper_bound_ref,
                    lower_bound_c=parsed.lower_bound_c,
                    upper_bound_c=parsed.upper_bound_c,
                    best_bid=best_bid,
                    best_ask=best_ask,
                    no_best_bid=_derive_no_best_bid(best_ask),
                    no_best_ask=_derive_no_best_ask(best_bid),
                    tick_size=parse_decimal(market_payload.get("tickSize"), "0.01"),
                    min_order_size=parse_decimal(market_payload.get("minOrderSize"), "1"),
                    active=bool(market_payload.get("active", True)),
                )
            )

        if not normalized_buckets:
            return MarketRejectionRecord(
                market_event_id=f"{city.city_key}:{event_id or 'unknown'}",
                city_key=city.city_key,
                reason=MarketRejectionReason.NO_BUCKETS,
                details="no market outcomes could be normalized into temperature buckets",
            )

        return TemperatureMarketEvent(
            market_event_id=f"{city.city_key}:{event_id or title.casefold().replace(' ', '-')}",
            city_key=city.city_key,
            display_name=city.display_name,
            timezone=city.timezone,
            target_date=target_date,
            event_id=event_id or f"{city.city_key}:{title.casefold()}",
            event_slug=str(event_payload.get("slug") or event_id or title.casefold().replace(" ", "-")),
            metric=metric,
            resolution_source=resolution_source,
            state=TemperatureMarketState.NORMALIZED,
            buckets=sorted(
                normalized_buckets,
                key=lambda item: (
                    item.lower_bound_c if item.lower_bound_c is not None else parse_decimal("-999"),
                    item.upper_bound_c if item.upper_bound_c is not None else parse_decimal("999"),
                ),
            ),
        )

    @staticmethod
    def _resolve_binary_token_ids(market_payload: dict[str, Any]) -> tuple[str | None, str | None]:
        token_ids = [str(item) for item in parse_json_list_field(market_payload.get("clobTokenIds"))]
        outcomes = [str(item).strip().lower() for item in parse_json_list_field(market_payload.get("outcomes"))]
        if not token_ids:
            return None, None
        if not outcomes:
            return token_ids[0], token_ids[1] if len(token_ids) > 1 else None
        yes_token_id = None
        no_token_id = None
        for idx, outcome in enumerate(outcomes):
            if idx >= len(token_ids):
                continue
            if outcome == "yes":
                yes_token_id = token_ids[idx]
            elif outcome == "no":
                no_token_id = token_ids[idx]
        return yes_token_id or token_ids[0], no_token_id

    @staticmethod
    def _infer_target_date(event_payload: dict[str, Any], timezone_name: str) -> date:
        end_date = parse_datetime(event_payload.get("endDate") or event_payload.get("end_date"))
        if end_date is None:
            for market_payload in event_payload.get("markets") or []:
                if not isinstance(market_payload, dict):
                    continue
                end_date = parse_datetime(market_payload.get("endDate") or market_payload.get("end_date"))
                if end_date is not None:
                    break
        if end_date is None:
            raise ConfigurationError("gamma event payload must contain an endDate to infer target_date")
        if timezone_name:
            return end_date.astimezone(ZoneInfo(timezone_name)).date()
        return end_date.date()

    def _enrich_event_payload(self, event_payload: dict[str, Any]) -> dict[str, Any]:
        merged = dict(event_payload)
        event_id = str(event_payload.get("id") or "").strip()
        if self._search_source is not None and event_id:
            detail_getter = getattr(self._search_source, "get_event", None)
            if callable(detail_getter):
                try:
                    detailed_payload = detail_getter(event_id)
                except Exception:
                    detailed_payload = None
                if isinstance(detailed_payload, dict):
                    merged.update(detailed_payload)
        return merged

    @staticmethod
    def _looks_like_temperature_event(event_payload: dict[str, Any]) -> bool:
        haystacks = [
            str(event_payload.get("title") or ""),
            str(event_payload.get("question") or ""),
            str(event_payload.get("slug") or ""),
        ]
        lowered = " | ".join(haystacks).casefold()
        return any(keyword in lowered for keyword in _TEMPERATURE_KEYWORDS)


def _parse_optional_decimal(value: Any) -> Any:
    if value in (None, ""):
        return None
    return parse_decimal(value)


def _infer_temperature_metric(event_payload: dict[str, Any]) -> TemperatureMetric | None:
    text_haystack = " | ".join(
        [
            str(event_payload.get("title") or ""),
            str(event_payload.get("question") or ""),
            str(event_payload.get("description") or ""),
            str(event_payload.get("rules") or ""),
            str(event_payload.get("resolutionSource") or ""),
            str(event_payload.get("resolution_source") or ""),
        ]
    )
    slug = str(event_payload.get("slug") or "")
    high_match = any(pattern.search(text_haystack) for pattern in _HIGH_TEMPERATURE_PATTERNS) or any(
        pattern.search(slug) for pattern in _HIGH_TEMPERATURE_SLUG_PATTERNS
    )
    low_match = any(pattern.search(text_haystack) for pattern in _LOW_TEMPERATURE_PATTERNS) or any(
        pattern.search(slug) for pattern in _LOW_TEMPERATURE_SLUG_PATTERNS
    )
    if high_match and not low_match:
        return TemperatureMetric.DAILY_HIGH
    if low_match and not high_match:
        return TemperatureMetric.DAILY_LOW
    return None


def _derive_no_best_bid(best_ask: Any) -> Any:
    if best_ask is None:
        return None
    derived = parse_decimal("1") - best_ask
    if derived <= 0 or derived >= 1:
        return None
    return derived


def _derive_no_best_ask(best_bid: Any) -> Any:
    if best_bid is None:
        return None
    derived = parse_decimal("1") - best_bid
    if derived <= 0 or derived >= 1:
        return None
    return derived


def _clean_city_name(value: str) -> str | None:
    cleaned = value.strip(" ,.;:-")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or None


def _city_public_search_queries(city_key: str) -> tuple[str, ...]:
    normalized = " ".join(str(city_key).split()).casefold()
    if not normalized:
        return ()
    override = _CITY_PUBLIC_SEARCH_QUERY_OVERRIDES.get(normalized)
    if override is not None:
        return override
    return (" ".join(part.capitalize() for part in normalized.split()),)


@lru_cache(maxsize=1)
def _supplemental_global_temperature_city_queries() -> tuple[str, ...]:
    from pm_path_arb.temperature.forecast.observations import (
        _WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY,
        _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY,
    )

    city_keys = set(_WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY) | set(
        _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY
    )
    queries: list[str] = []
    seen: set[str] = set()
    for city_key in sorted(city_keys):
        for query in _city_public_search_queries(city_key):
            normalized_query = query.casefold()
            if not normalized_query or normalized_query in seen:
                continue
            seen.add(normalized_query)
            queries.append(query)
    return tuple(queries)
