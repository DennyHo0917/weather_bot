from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class TemperatureExposureSnapshot(TemperatureBaseModel):
    bucket_notionals: dict[str, Decimal] = Field(default_factory=dict)
    event_notionals: dict[str, Decimal] = Field(default_factory=dict)
    city_day_notionals: dict[str, Decimal] = Field(default_factory=dict)
    global_notional_usd: Decimal = Decimal("0")
    open_order_reserved_collateral_usd: Decimal = Decimal("0")
    realized_pnl_usd: Decimal = Decimal("0")
    unrealized_pnl_usd: Decimal = Decimal("0")
    consecutive_execution_failures: int = 0
    unfilled_churn_by_event: dict[str, int] = Field(default_factory=dict)
    active_bucket_count_by_event: dict[str, int] = Field(default_factory=dict)
    open_position_token_ids: set[str] = Field(default_factory=set)
    open_order_token_ids: set[str] = Field(default_factory=set)

    @staticmethod
    def city_day_key(city_key: str, target_date: date) -> str:
        return f"{city_key}:{target_date.isoformat()}"

    def bucket_notional(self, token_id: str) -> Decimal:
        return self.bucket_notionals.get(token_id, Decimal("0"))

    def event_notional(self, market_event_id: str) -> Decimal:
        return self.event_notionals.get(market_event_id, Decimal("0"))

    def city_day_notional(self, city_key: str, target_date: date) -> Decimal:
        return self.city_day_notionals.get(self.city_day_key(city_key, target_date), Decimal("0"))

    def event_bucket_count(self, market_event_id: str) -> int:
        return self.active_bucket_count_by_event.get(market_event_id, 0)

    def event_churn(self, market_event_id: str) -> int:
        return self.unfilled_churn_by_event.get(market_event_id, 0)
