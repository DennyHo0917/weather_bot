from __future__ import annotations

from decimal import Decimal

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class TemperatureBacktestReport(TemperatureBaseModel):
    run_id: str
    step_count: int
    cycle_count: int
    filled_entry_count: int
    filled_exit_count: int
    open_position_count: int
    gross_entry_cost_usd: Decimal
    gross_exit_proceeds_usd: Decimal
    settlement_value_usd: Decimal
    net_pnl_usd: Decimal
