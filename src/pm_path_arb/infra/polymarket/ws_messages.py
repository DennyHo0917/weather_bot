from __future__ import annotations

from decimal import Decimal
from typing import Any

from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.infra.polymarket.parsing import parse_datetime, parse_decimal


def parse_book_message(message: dict[str, Any]) -> tuple[list[PriceLevel], list[PriceLevel]]:
    bids = [
        PriceLevel(price=parse_decimal(level["price"]), quantity=parse_decimal(level["size"]))
        for level in message.get("bids", [])
    ]
    asks = [
        PriceLevel(price=parse_decimal(level["price"]), quantity=parse_decimal(level["size"]))
        for level in message.get("asks", [])
    ]
    return bids, asks


def parse_price_change_level(change: dict[str, Any]) -> tuple[Decimal, Decimal, str]:
    price = parse_decimal(change["price"])
    size = parse_decimal(change["size"])
    side = str(change["side"]).upper()
    return price, size, side


def parse_timestamp(message: dict[str, Any]):
    return parse_datetime(message.get("timestamp"))

