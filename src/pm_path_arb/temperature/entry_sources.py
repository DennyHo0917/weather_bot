from __future__ import annotations

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.models.decisions import TradeCandidate
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.types import TemperatureEntrySource

_SAME_DAY_ORDINARY_BUY_NO_DECISION_REASONS = {"same_day_prediction_outside_range_no"}
_NEW_HIGH_BREAKOUT_BUY_NO_DECISION_REASONS = {
    "official_new_high_invalidated_lower_exact_bucket",
}
_PULLBACK_BREAKOUT_BUY_NO_DECISION_REASONS = {
    "official_first_pullback_invalidated_higher_bucket",
}
_PRE_BREAKOUT_BUY_NO_DECISION_REASONS = {
    "official_pre_breakout_current_bucket",
}

_ORDINARY_BUY_NO_ENTRY_REASONS = {
    "buy_no_same_day_band_entry",
}
_NEW_HIGH_BREAKOUT_BUY_NO_ENTRY_REASONS = {
    "buy_no_same_day_new_high_breakout_entry",
    "buy_no_same_day_breakout_entry",
}
_PULLBACK_BREAKOUT_BUY_NO_ENTRY_REASONS = {
    "buy_no_same_day_pullback_breakout_entry",
}
_PRE_BREAKOUT_BUY_NO_ENTRY_REASONS = {
    "buy_no_same_day_pre_breakout_entry",
}


def entry_source_from_candidate(candidate: TradeCandidate) -> TemperatureEntrySource | None:
    if candidate.side != "buy_no":
        return None
    if candidate.decision_reason in _SAME_DAY_ORDINARY_BUY_NO_DECISION_REASONS:
        return TemperatureEntrySource.ORDINARY
    if candidate.decision_reason in _NEW_HIGH_BREAKOUT_BUY_NO_DECISION_REASONS:
        return TemperatureEntrySource.BREAKOUT
    if candidate.decision_reason in _PULLBACK_BREAKOUT_BUY_NO_DECISION_REASONS:
        return TemperatureEntrySource.PULLBACK
    if candidate.decision_reason in _PRE_BREAKOUT_BUY_NO_DECISION_REASONS:
        return TemperatureEntrySource.PRE_BREAKOUT
    return None


def entry_source_from_intent_reason(reason: str | None) -> TemperatureEntrySource | None:
    if reason in _ORDINARY_BUY_NO_ENTRY_REASONS:
        return TemperatureEntrySource.ORDINARY
    if reason in _NEW_HIGH_BREAKOUT_BUY_NO_ENTRY_REASONS:
        return TemperatureEntrySource.BREAKOUT
    if reason in _PULLBACK_BREAKOUT_BUY_NO_ENTRY_REASONS:
        return TemperatureEntrySource.PULLBACK
    if reason in _PRE_BREAKOUT_BUY_NO_ENTRY_REASONS:
        return TemperatureEntrySource.PRE_BREAKOUT
    return None


def entry_source_from_order(order: TemperatureOrder) -> TemperatureEntrySource | None:
    if order.side is not Side.BUY or order.position_id is not None:
        return None
    if order.entry_source is not None:
        return order.entry_source
    return entry_source_from_intent_reason(order.rationale)


def is_ordinary_entry_reason(reason: str | None) -> bool:
    return reason in _ORDINARY_BUY_NO_ENTRY_REASONS
