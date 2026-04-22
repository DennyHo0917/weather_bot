from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from pydantic import Field

from pm_path_arb.temperature.backtest.reporting import TemperatureBacktestReport
from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.execution import PaperFillModel, TemperaturePaperExecutionSimulator
from pm_path_arb.temperature.models import TemperatureRun
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.orchestration import (
    TemperaturePaperBatchResult,
    TemperaturePaperCycleInput,
    TemperaturePaperRuntime,
    TemperaturePaperScheduler,
)
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import TemperatureRuntimeMode


class TemperatureBacktestInput(TemperatureBaseModel):
    cycles: list[TemperaturePaperCycleInput] = Field(default_factory=list)
    steps: list["TemperatureBacktestStep"] = Field(default_factory=list)
    resolution_payouts_by_token: dict[str, Decimal] = Field(default_factory=dict)


class TemperatureBacktestStep(TemperatureBaseModel):
    at: datetime
    cycles: list[TemperaturePaperCycleInput] = Field(default_factory=list)


class TemperatureBacktestBatchResult(TemperatureBaseModel):
    run: TemperatureRun
    batch_result: TemperaturePaperBatchResult
    step_results: list[TemperaturePaperBatchResult] = Field(default_factory=list)
    report: TemperatureBacktestReport


class TemperatureBacktestSimulator:
    def __init__(
        self,
        *,
        runtime: TemperaturePaperRuntime | None = None,
        fill_model: PaperFillModel = PaperFillModel.TOP_OF_BOOK,
    ) -> None:
        self._runtime = runtime or TemperaturePaperRuntime()
        self._fill_model = fill_model

    def run(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        backtest_input: TemperatureBacktestInput,
        now: datetime,
        run_id: str | None = None,
    ) -> TemperatureBacktestBatchResult:
        run, _ = self._runtime.start(
            active_city_keys=self._active_city_keys(
                strategy_config=strategy_config,
                backtest_input=backtest_input,
            ),
            now=now,
            run_id=run_id or f"backtest-{uuid4().hex[:10]}",
        )
        run = run.model_copy(update={"mode": TemperatureRuntimeMode.BACKTEST})
        scheduler = TemperaturePaperScheduler(
            runtime=self._runtime,
            simulator=TemperaturePaperExecutionSimulator(fill_model=self._fill_model),
        )
        steps = self._normalized_steps(backtest_input=backtest_input, now=now)
        working_ledger = None
        working_exposure = TemperatureExposureSnapshot()
        step_results: list[TemperaturePaperBatchResult] = []
        for step in sorted(steps, key=lambda item: item.at):
            batch_result = scheduler.run_batch(
                run=run,
                cycle_inputs=step.cycles,
                exposure=working_exposure,
                kill_switch=TemperatureKillSwitchState(),
                alpha=strategy_config.alpha,
                pricing=strategy_config.pricing,
                execution=strategy_config.execution,
                risk=strategy_config.risk,
                forecast=strategy_config.forecast,
                now=step.at,
                same_day_buy_no_start_local_time=strategy_config.universe.local_start_time,
                same_day_buy_no_start_local_time_by_city=(
                    strategy_config.universe.city_entry_hour_map
                ),
                ledger=working_ledger,
            )
            step_results.append(batch_result)
            working_ledger = batch_result.ledger
            working_exposure = batch_result.exposure

        batch_result = step_results[-1] if step_results else TemperaturePaperBatchResult(exposure=working_exposure)
        report = self._build_report(
            run_id=run.run_id,
            step_results=step_results,
            resolution_payouts_by_token=backtest_input.resolution_payouts_by_token,
        )
        return TemperatureBacktestBatchResult(
            run=run,
            batch_result=batch_result,
            step_results=step_results,
            report=report,
        )

    @staticmethod
    def _build_report(
        *,
        run_id: str,
        step_results: list[TemperaturePaperBatchResult],
        resolution_payouts_by_token: dict[str, Decimal],
    ) -> TemperatureBacktestReport:
        gross_entry_cost = Decimal("0")
        gross_exit_proceeds = Decimal("0")
        filled_entry_count = 0
        filled_exit_count = 0

        for batch_result in step_results:
            for output in batch_result.outputs:
                if output.execution_result is None:
                    continue
                for intent_result in output.execution_result.intent_results:
                    if not intent_result.filled or intent_result.order is None:
                        continue
                    notional = intent_result.order.price * intent_result.order.original_size
                    if intent_result.intent.action.value == "exit":
                        gross_exit_proceeds += notional
                        filled_exit_count += 1
                    else:
                        gross_entry_cost += notional
                        filled_entry_count += 1

        final_ledger = step_results[-1].ledger if step_results else None
        settlement_value = sum(
            (
                position.open_size * resolution_payouts_by_token.get(token_id, Decimal("0"))
                for token_id, position in (final_ledger.positions.items() if final_ledger is not None else [])
            ),
            start=Decimal("0"),
        )
        net_pnl = gross_exit_proceeds + settlement_value - gross_entry_cost
        return TemperatureBacktestReport(
            run_id=run_id,
            step_count=len(step_results),
            cycle_count=sum(len(batch_result.outputs) for batch_result in step_results),
            filled_entry_count=filled_entry_count,
            filled_exit_count=filled_exit_count,
            open_position_count=len(final_ledger.positions) if final_ledger is not None else 0,
            gross_entry_cost_usd=gross_entry_cost,
            gross_exit_proceeds_usd=gross_exit_proceeds,
            settlement_value_usd=settlement_value,
            net_pnl_usd=net_pnl,
        )

    @staticmethod
    def _active_city_keys(
        *,
        strategy_config: TemperatureStrategyConfig,
        backtest_input: TemperatureBacktestInput,
    ) -> list[str]:
        if strategy_config.universe.target_cities:
            return strategy_config.universe.target_cities
        steps = (
            backtest_input.steps
            if backtest_input.steps
            else [TemperatureBacktestStep(at=datetime.min, cycles=backtest_input.cycles)]
        )
        return sorted(
            {
                cycle.event.city_key
                for step in steps
                for cycle in step.cycles
            }
        )

    @staticmethod
    def _normalized_steps(
        *,
        backtest_input: TemperatureBacktestInput,
        now: datetime,
    ) -> list[TemperatureBacktestStep]:
        if backtest_input.steps:
            return list(backtest_input.steps)
        return [TemperatureBacktestStep(at=now, cycles=list(backtest_input.cycles))]


TemperatureBacktestInput.model_rebuild()
