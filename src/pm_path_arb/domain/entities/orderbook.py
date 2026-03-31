from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from pm_path_arb.common.types import MarketId
from pm_path_arb.domain.value_objects.price_level import PriceLevel


class OrderBook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    market_id: MarketId
    bids: list[PriceLevel]
    asks: list[PriceLevel]
    ts_local: datetime
    ts_exchange: datetime | None = None

