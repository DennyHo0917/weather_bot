from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import PositionState, ResolutionState, TemperatureEntrySource


class PositionThesis(TemperatureBaseModel):
    position_id: str
    token_id: str
    status: PositionState = PositionState.OPEN
    resolution_state: ResolutionState = ResolutionState.AWAITING_OFFICIAL_RESULT
    entry_fair_value: Decimal
    latest_fair_value: Decimal
    entry_distribution_id: str
    latest_distribution_id: str
    entry_price: Decimal
    current_price: Decimal | None = None
    open_size: Decimal
    ordinary_open_size: Decimal = Decimal("0")
    breakout_open_size: Decimal = Decimal("0")
    pullback_open_size: Decimal = Decimal("0")
    pre_breakout_open_size: Decimal = Decimal("0")
    ordinary_passive_exit_threshold_size: Decimal | None = None
    exit_required: bool = False
    created_at: datetime
    updated_at: datetime

    def classified_open_size(self) -> Decimal:
        return (
            self.ordinary_open_size
            + self.breakout_open_size
            + self.pullback_open_size
            + self.pre_breakout_open_size
        )

    def unclassified_open_size(self) -> Decimal:
        return max(self.open_size - self.classified_open_size(), Decimal("0"))

    def source_open_size(
        self,
        source: TemperatureEntrySource,
        *,
        include_unclassified_in_ordinary: bool = False,
    ) -> Decimal:
        if source is TemperatureEntrySource.ORDINARY:
            base = self.ordinary_open_size
            if include_unclassified_in_ordinary:
                base += self.unclassified_open_size()
            return base
        if source is TemperatureEntrySource.BREAKOUT:
            return self.breakout_open_size
        if source is TemperatureEntrySource.PULLBACK:
            return self.pullback_open_size
        if source is TemperatureEntrySource.PRE_BREAKOUT:
            return self.pre_breakout_open_size
        return Decimal("0")
