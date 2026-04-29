from __future__ import annotations

from decimal import Decimal


def _spread_component(best_bid: Decimal | None, best_ask: Decimal | None, tick_size: Decimal) -> Decimal:
    if best_bid is None or best_ask is None:
        return Decimal("0")
    spread = best_ask - best_bid - tick_size
    if spread <= 0:
        return Decimal("0")
    return spread / Decimal("2")


def estimate_fee_cost(price: Decimal, *, fee_rate_bps: Decimal = Decimal("0")) -> Decimal:
    if fee_rate_bps <= 0:
        return Decimal("0")
    fee_rate = fee_rate_bps / Decimal("10000")
    return fee_rate * price * (Decimal("1") - price)


def entry_fill_penalty(
    *,
    base_fill_penalty: Decimal,
    best_bid: Decimal | None,
    best_ask: Decimal | None,
    tick_size: Decimal,
) -> Decimal:
    return base_fill_penalty + _spread_component(best_bid, best_ask, tick_size)


def exit_fill_penalty(
    *,
    base_fill_penalty: Decimal,
    best_bid: Decimal | None,
    best_ask: Decimal | None,
    tick_size: Decimal,
    repricing_count: int,
) -> Decimal:
    return base_fill_penalty + _spread_component(best_bid, best_ask, tick_size) + (
        Decimal(repricing_count) * tick_size
    )


def max_entry_price(
    *,
    probability: Decimal,
    fee_cost: Decimal,
    fill_penalty: Decimal,
    stale_penalty: Decimal,
    entry_ev_threshold: Decimal,
) -> Decimal:
    return probability - fee_cost - fill_penalty - stale_penalty - entry_ev_threshold


def min_exit_price(
    *,
    probability: Decimal,
    fee_cost: Decimal,
    fill_penalty: Decimal,
    exit_ev_threshold: Decimal,
) -> Decimal:
    return probability + fee_cost + fill_penalty + exit_ev_threshold
