from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from pm_path_arb.common.types import MarketId, Side
from pm_path_arb.domain.value_objects.price_level import PriceLevelFill


class DepthQuote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    market_id: MarketId
    side: Side
    requested_qty: Decimal
    executable_qty: Decimal
    avg_price: Decimal | None
    gross_cost: Decimal
    fully_fillable: bool
    price_levels_used: list[PriceLevelFill]
    ts_local: datetime

