from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from pm_path_arb.temperature.models.common import ResolutionSource, TemperatureBaseModel
from pm_path_arb.temperature.types import TemperatureBucketShape, TemperatureMarketState, TemperatureMetric


class TemperatureBucketMarket(TemperatureBaseModel):
    bucket_market_id: str
    token_id: str
    condition_id: str
    raw_label: str
    bucket_label: str
    bucket_shape: TemperatureBucketShape
    lower_bound_c: Decimal | None = None
    upper_bound_c: Decimal | None = None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    tick_size: Decimal
    min_order_size: Decimal
    active: bool = True

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        if self.bucket_shape is TemperatureBucketShape.EXACT:
            if self.lower_bound_c is None or self.upper_bound_c is None:
                raise ValueError("exact buckets require both bounds")
            if self.lower_bound_c != self.upper_bound_c:
                raise ValueError("exact buckets require matching bounds")
        elif self.bucket_shape is TemperatureBucketShape.BOUNDED:
            if self.lower_bound_c is None or self.upper_bound_c is None:
                raise ValueError("bounded buckets require both bounds")
            if self.lower_bound_c >= self.upper_bound_c:
                raise ValueError("bounded buckets require lower_bound_c < upper_bound_c")
        elif self.bucket_shape is TemperatureBucketShape.OPEN_LOW:
            if self.lower_bound_c is not None or self.upper_bound_c is None:
                raise ValueError("open_low buckets require only upper_bound_c")
        elif self.bucket_shape is TemperatureBucketShape.OPEN_HIGH:
            if self.lower_bound_c is None or self.upper_bound_c is not None:
                raise ValueError("open_high buckets require only lower_bound_c")
        return self


class TemperatureMarketEvent(TemperatureBaseModel):
    market_event_id: str
    city_key: str
    display_name: str
    timezone: str
    target_date: date
    event_id: str
    event_slug: str
    metric: TemperatureMetric = TemperatureMetric.DAILY_HIGH
    resolution_source: ResolutionSource
    state: TemperatureMarketState = TemperatureMarketState.DISCOVERED
    buckets: list[TemperatureBucketMarket] = Field(default_factory=list)
    discovered_at: datetime | None = None
    updated_at: datetime | None = None

