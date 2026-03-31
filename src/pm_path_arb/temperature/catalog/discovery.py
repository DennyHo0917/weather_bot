from __future__ import annotations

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
from pm_path_arb.temperature.models.common import ResolutionSource, TemperatureBaseModel
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.types import TemperatureMarketState, TemperatureMetric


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
    ) -> None:
        self._search_source = search_source
        self._bucket_parser = bucket_parser or TemperatureBucketLabelParser()
        self._eligibility_service = eligibility_service or TemperatureMarketEligibilityService()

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
                    deduped_events[event_key] = event
        return self.discover_from_event_payloads(city, deduped_events.values())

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

    def _normalize_event(
        self,
        city: CatalogCityContext,
        event_payload: dict[str, Any],
    ) -> TemperatureMarketEvent | MarketRejectionRecord:
        event_id = str(event_payload.get("id") or event_payload.get("slug") or "")
        title = str(event_payload.get("title") or event_payload.get("question") or city.display_name)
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
        resolution_source_text = str(
            event_payload.get("resolutionSource") or event_payload.get("resolution_source") or ""
        ).strip()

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

            token_id = self._resolve_yes_token_id(market_payload)
            if token_id is None:
                continue
            normalized_buckets.append(
                TemperatureBucketMarket(
                    bucket_market_id=str(
                        market_payload.get("id")
                        or market_payload.get("conditionId")
                        or f"{event_id}:{token_id}"
                    ),
                    token_id=token_id,
                    condition_id=str(market_payload.get("conditionId") or market_payload.get("id") or token_id),
                    raw_label=parsed.raw_label,
                    bucket_label=parsed.normalized_label,
                    bucket_shape=parsed.bucket_shape,
                    lower_bound_c=parsed.lower_bound_c,
                    upper_bound_c=parsed.upper_bound_c,
                    best_bid=_parse_optional_decimal(market_payload.get("bestBid")),
                    best_ask=_parse_optional_decimal(market_payload.get("bestAsk")),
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
            metric=TemperatureMetric.DAILY_HIGH,
            resolution_source=ResolutionSource(
                source_name=resolution_source_text or "unknown_resolution_source",
                timezone=city.timezone,
                metric=TemperatureMetric.DAILY_HIGH,
                url=resolution_source_text or None,
            ),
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
    def _resolve_yes_token_id(market_payload: dict[str, Any]) -> str | None:
        token_ids = [str(item) for item in parse_json_list_field(market_payload.get("clobTokenIds"))]
        outcomes = [str(item).strip().lower() for item in parse_json_list_field(market_payload.get("outcomes"))]
        if not token_ids:
            return None
        if not outcomes:
            return token_ids[0]
        for idx, outcome in enumerate(outcomes):
            if outcome == "yes" and idx < len(token_ids):
                return token_ids[idx]
        return token_ids[0]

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


def _parse_optional_decimal(value: Any) -> Any:
    if value in (None, ""):
        return None
    return parse_decimal(value)
