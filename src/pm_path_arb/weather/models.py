from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ResolvedCity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_key: str
    requested_name: str
    display_name: str
    timezone: str
    latitude: float
    longitude: float
    country_code: str | None = None
    country: str | None = None
    admin1: str | None = None
    reference_unit: str
    wunderground_url: str
    market_terms: tuple[str, ...]


class CityResolutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested_name: str
    status: str
    city: ResolvedCity | None = None
    warnings: list[str] = Field(default_factory=list)


class TemperatureBucket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition_id: str
    token_id: str
    opposite_token_id: str | None = None
    market_id: str | None = None
    market_slug: str | None = None
    question: str
    outcome: str = "Yes"
    bucket_values: tuple[int, ...]
    lower_bound_c: Decimal | None = None
    upper_bound_c: Decimal | None = None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    tick_size: Decimal = Decimal("0.01")
    min_order_size: Decimal = Decimal("1")
    active: bool = True
    closed: bool = False

    def matches(self, target_value: int) -> bool:
        target = Decimal(target_value)
        if self.lower_bound_c is not None and self.upper_bound_c is not None:
            return self.lower_bound_c <= target <= self.upper_bound_c
        if self.lower_bound_c is not None:
            return target >= self.lower_bound_c
        if self.upper_bound_c is not None:
            return target <= self.upper_bound_c
        return target_value in set(self.bucket_values)


class WeatherMarketSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_key: str
    display_name: str
    timezone: str
    target_date: date
    event_id: str | None = None
    event_slug: str | None = None
    event_title: str | None = None
    description: str | None = None
    resolution_source: str | None = None
    source_url: str | None = None
    unit: str = "C"
    buckets: list[TemperatureBucket]
    warnings: list[str] = Field(default_factory=list)


class TemperatureReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_date: date
    source_url: str
    source_unit: str
    high_f: Decimal
    high_c: Decimal
    hourly_source_url: str | None = None
    hourly_high_f: Decimal | None = None
    hourly_high_c: Decimal | None = None
    hourly_points: list["HourlyTemperaturePoint"] = Field(default_factory=list)
    fetched_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_shape(cls, payload):
        if not isinstance(payload, dict):
            return payload
        data = dict(payload)
        if "high_f" in data:
            return data
        legacy_value = data.pop("high_value", None)
        source_unit = str(data.get("source_unit") or "").strip().upper()
        high_c = data.get("high_c")
        if legacy_value is not None and source_unit == "F":
            data["high_f"] = legacy_value
            data["source_unit"] = "F"
            return data
        if high_c is not None:
            high_c_decimal = Decimal(str(high_c))
            data["high_f"] = ((high_c_decimal * Decimal("9")) / Decimal("5")) + Decimal("32")
            data["source_unit"] = "F"
            return data
        if legacy_value is not None:
            data["high_f"] = legacy_value
            data["source_unit"] = "F"
        return data


class HourlyTemperaturePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_time: datetime
    temperature_f: Decimal
    temperature_c: Decimal
    feels_like_f: Decimal | None = None
    feels_like_c: Decimal | None = None
    condition: str | None = None


class WeatherSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_bucket_values: list[int]
    shares_per_bucket: Decimal
    reference_high_c: Decimal


class WeatherOrderAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    city_key: str
    token_id: str
    condition_id: str
    target_bucket_value: int | None = None
    order_id: str | None = None
    price: Decimal | None = None
    size: Decimal | None = None
    reason: str | None = None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None
    tick_size: Decimal | None = None
    computed_target_price: Decimal | None = None
    paired_combo_total_price: Decimal | None = None
    paired_entry_cost_cap: Decimal | None = None


class CityScheduleDayState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_key: str
    local_date: date
    timezone: str
    missed_order_window: bool = False
    reference: TemperatureReference | None = None
    target_bucket_values: list[int] = Field(default_factory=list)
    shares_per_bucket: Decimal | None = None
    order_window_opened_at: datetime | None = None
    last_order_check_at: datetime | None = None
    last_updated_at: datetime | None = None


class CityScheduleLedger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: dict[str, CityScheduleDayState] = Field(default_factory=dict)
    last_redeem_check_at: datetime | None = None


class WeatherCityExecutionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_key: str
    display_name: str | None = None
    timezone: str | None = None
    target_date: date | None = None
    local_today: date | None = None
    status: str
    resolution_status: str = "resolved"
    schedule_status: str | None = None
    next_order_at: str | None = None
    event_id: str | None = None
    event_slug: str | None = None
    market_date: date | None = None
    same_local_day: bool | None = None
    reference_high_f: Decimal | None = None
    reference_high_c: Decimal | None = None
    hourly_high_f: Decimal | None = None
    hourly_high_c: Decimal | None = None
    reference_interval_low_f: Decimal | None = None
    reference_interval_high_f: Decimal | None = None
    reference_interval_low_c: Decimal | None = None
    reference_interval_high_c: Decimal | None = None
    target_bucket_values: list[int] = Field(default_factory=list)
    matched_bucket_values: list[int] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    actions: list[WeatherOrderAction] = Field(default_factory=list)


class WeatherCycleReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created_at: datetime
    mode: str
    available_balance_usd: Decimal | None = None
    effective_available_balance_usd: Decimal | None = None
    discovered_market_count: int
    active_city_count: int
    created_order_count: int
    canceled_order_count: int
    repriced_order_count: int
    warnings: list[str]
    cities: list[WeatherCityExecutionReport]
