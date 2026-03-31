from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class PriceLevel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    price: Decimal
    quantity: Decimal


class PriceLevelFill(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    price: Decimal
    quantity: Decimal
    notional: Decimal

