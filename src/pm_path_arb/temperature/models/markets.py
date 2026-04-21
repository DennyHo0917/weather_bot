from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Self

from pydantic import Field, model_validator

from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.temperature.models.common import ResolutionSource, TemperatureBaseModel
from pm_path_arb.temperature.types import TemperatureBucketShape, TemperatureMarketState, TemperatureMetric


class TemperatureBucketMarket(TemperatureBaseModel):
    bucket_market_id: str
    token_id: str
    yes_token_id: str | None = None
    no_token_id: str | None = None
    condition_id: str
    raw_label: str
    bucket_label: str
    bucket_shape: TemperatureBucketShape
    reference_unit: str = "C"
    lower_bound_ref: Decimal | None = None
    upper_bound_ref: Decimal | None = None
    lower_bound_c: Decimal | None = None
    upper_bound_c: Decimal | None = None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    bid_levels: tuple[PriceLevel, ...] = Field(default_factory=tuple)
    ask_levels: tuple[PriceLevel, ...] = Field(default_factory=tuple)
    no_best_bid: Decimal | None = None
    no_best_ask: Decimal | None = None
    no_bid_levels: tuple[PriceLevel, ...] = Field(default_factory=tuple)
    no_ask_levels: tuple[PriceLevel, ...] = Field(default_factory=tuple)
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
            if self.lower_bound_c > self.upper_bound_c:
                raise ValueError("bounded buckets require lower_bound_c <= upper_bound_c")
        elif self.bucket_shape is TemperatureBucketShape.OPEN_LOW:
            if self.lower_bound_c is not None or self.upper_bound_c is None:
                raise ValueError("open_low buckets require only upper_bound_c")
        elif self.bucket_shape is TemperatureBucketShape.OPEN_HIGH:
            if self.lower_bound_c is None or self.upper_bound_c is not None:
                raise ValueError("open_high buckets require only lower_bound_c")
        return self

    def integer_bounds(self, *, unit: str | None = None) -> tuple[int | None, int | None]:
        target_unit = (unit or self.reference_unit or "C").strip().upper()
        lower = self.lower_bound_ref if target_unit == "F" else self.lower_bound_c
        upper = self.upper_bound_ref if target_unit == "F" else self.upper_bound_c
        return (
            int(lower.to_integral_value(rounding=ROUND_CEILING)) if lower is not None else None,
            int(upper.to_integral_value(rounding=ROUND_FLOOR)) if upper is not None else None,
        )

    def contains_integer_value(self, value: int, *, unit: str | None = None) -> bool:
        lower, upper = self.integer_bounds(unit=unit)
        if lower is not None and value < lower:
            return False
        if upper is not None and value > upper:
            return False
        return lower is not None or upper is not None

    def strictly_below_integer_value(self, value: int, *, unit: str | None = None) -> bool:
        _lower, upper = self.integer_bounds(unit=unit)
        return upper is not None and upper < value

    def strictly_above_integer_value(self, value: int, *, unit: str | None = None) -> bool:
        lower, _upper = self.integer_bounds(unit=unit)
        return lower is not None and lower > value

    @property
    def primary_yes_token_id(self) -> str:
        return self.yes_token_id or self.token_id

    @property
    def second_best_bid(self) -> Decimal | None:
        if len(self.bid_levels) < 2:
            return None
        return self.bid_levels[1].price

    @property
    def second_best_ask(self) -> Decimal | None:
        if len(self.ask_levels) < 2:
            return None
        return self.ask_levels[1].price

    def as_no_bucket(self) -> Self | None:
        if not self.no_token_id:
            return None
        return self.model_copy(
            update={
                "token_id": self.no_token_id,
                "best_bid": self.no_best_bid,
                "best_ask": self.no_best_ask,
                "bid_levels": self.no_bid_levels,
                "ask_levels": self.no_ask_levels,
            }
        )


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


def build_tradable_bucket_map(
    buckets: list[TemperatureBucketMarket] | tuple[TemperatureBucketMarket, ...],
) -> dict[str, TemperatureBucketMarket]:
    tradable: dict[str, TemperatureBucketMarket] = {}
    for bucket in buckets:
        tradable[bucket.token_id] = bucket
        if bucket.primary_yes_token_id != bucket.token_id:
            tradable[bucket.primary_yes_token_id] = bucket.model_copy(
                update={"token_id": bucket.primary_yes_token_id}
            )
        no_bucket = bucket.as_no_bucket()
        if no_bucket is not None:
            tradable[no_bucket.token_id] = no_bucket
    return tradable
