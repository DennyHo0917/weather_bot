from __future__ import annotations

from enum import Enum

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.types import TemperatureMarketState, TemperatureMetric


class MarketRejectionReason(str, Enum):
    WRONG_METRIC = "wrong_metric"
    NO_BUCKETS = "no_buckets"
    TOO_FEW_BUCKETS = "too_few_buckets"
    INACTIVE_BUCKET = "inactive_bucket"
    MISSING_ORDER_BOOK = "missing_order_book"
    MISSING_RESOLUTION_SOURCE = "missing_resolution_source"
    UNPARSEABLE_RESOLUTION_SOURCE = "unparseable_resolution_source"
    UNSUPPORTED_RESOLUTION_SOURCE = "unsupported_resolution_source"
    INVALID_STATE = "invalid_state"


class MarketRejectionRecord(TemperatureBaseModel):
    market_event_id: str
    city_key: str
    reason: MarketRejectionReason
    details: str


class EligibilityDecision(TemperatureBaseModel):
    eligible: bool
    reason: MarketRejectionReason | None = None
    details: str | None = None
    warnings: list[str] = Field(default_factory=list)


class TemperatureMarketEligibilityService:
    def evaluate(self, event: TemperatureMarketEvent) -> EligibilityDecision:
        if event.metric is not TemperatureMetric.DAILY_HIGH:
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.WRONG_METRIC,
                details="only daily_high metric is supported in phase 1",
            )
        if not event.buckets:
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.NO_BUCKETS,
                details="event contains no normalized buckets",
            )
        if len(event.buckets) < 2:
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.TOO_FEW_BUCKETS,
                details="event must expose multiple temperature outcomes",
            )
        if event.state not in {
            TemperatureMarketState.DISCOVERED,
            TemperatureMarketState.NORMALIZED,
            TemperatureMarketState.ELIGIBLE,
            TemperatureMarketState.TRADABLE,
        }:
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.INVALID_STATE,
                details=f"event state {event.state.value} is not eligible for catalog admission",
            )
        if not event.resolution_source.source_name:
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.MISSING_RESOLUTION_SOURCE,
                details="resolution source must be present",
            )
        if str(event.resolution_source.source_name).casefold() != "wunderground.com":
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.UNSUPPORTED_RESOLUTION_SOURCE,
                details="only wunderground.com settlement sources are allowed",
            )
        if event.resolution_source.metadata.get("parse_status") != "parsed":
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.UNPARSEABLE_RESOLUTION_SOURCE,
                details="resolution source must be parseable into a settlement contract",
            )
        if (
            event.resolution_source.url is None
            and event.resolution_source.station_name is None
            and event.resolution_source.station_id is None
        ):
            return EligibilityDecision(
                eligible=False,
                reason=MarketRejectionReason.UNPARSEABLE_RESOLUTION_SOURCE,
                details="resolution source must include a url or station identifier",
            )
        for bucket in event.buckets:
            if not bucket.active:
                return EligibilityDecision(
                    eligible=False,
                    reason=MarketRejectionReason.INACTIVE_BUCKET,
                    details=f"bucket {bucket.bucket_market_id} is inactive",
                )
            if bucket.best_bid is None and bucket.best_ask is None:
                return EligibilityDecision(
                    eligible=False,
                    reason=MarketRejectionReason.MISSING_ORDER_BOOK,
                    details=f"bucket {bucket.bucket_market_id} has no visible top-of-book",
                )
        return EligibilityDecision(eligible=True)
