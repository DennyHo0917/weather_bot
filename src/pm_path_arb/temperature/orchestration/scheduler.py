from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.entry_sources import is_ordinary_entry_reason
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.execution import (
    PaperExecutionBatchResult,
    PaperExecutionLedger,
    TemperaturePaperExecutionSimulator,
)
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    PricingSnapshot,
    TemperatureSameDayNoAnchorState,
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperatureNextDayNoAnchorState,
    TemperatureRun,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.markets import build_tradable_bucket_map
from pm_path_arb.temperature.orchestration.maintenance import (
    TemperatureInventoryMaintenanceService,
    TemperatureMaintenanceCycleResult,
)
from pm_path_arb.temperature.models.system import CycleSummaryRecord
from pm_path_arb.temperature.orchestration.cycle import TemperatureEntryCycleResult
from pm_path_arb.temperature.orchestration.runtime import TemperaturePaperRuntime
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.risk import (
    TemperatureExposureBuilder,
    TemperatureExposureSnapshot,
    TemperatureKillSwitchState,
)
from pm_path_arb.temperature.types import ExecutionIntentAction


class TemperaturePaperCycleInput(TemperatureBaseModel):
    event: TemperatureMarketEvent
    distribution: TemperatureDistribution
    forecast_snapshot: ForecastSnapshot
    city_profile: TemperatureCityProfile | None = None
    allow_buy_yes: bool = True
    allow_buy_no: bool = True
    allowed_token_ids: tuple[str, ...] | None = None
    same_day_no_anchor_state: TemperatureSameDayNoAnchorState | None = None
    next_day_no_anchor_state: TemperatureNextDayNoAnchorState | None = None
    remaining_t1_cycles: int | None = None
    fee_rate_bps: Decimal = Decimal("0")
    maintenance_only: bool = False
    allow_ordinary_buy_no_entry_during_maintenance: bool = False
    breakout_only: bool = False
    breakout_signal_types: tuple[str, ...] | None = None
    skip_inventory_maintenance: bool = False


class TemperaturePaperCycleOutput(TemperatureBaseModel):
    cycle_input: TemperaturePaperCycleInput
    cycle_result: TemperatureEntryCycleResult
    pricing_snapshot: PricingSnapshot
    cycle_summary: CycleSummaryRecord
    maintenance_result: TemperatureMaintenanceCycleResult = Field(default_factory=TemperatureMaintenanceCycleResult)
    execution_result: PaperExecutionBatchResult | None = None


class TemperaturePaperBatchResult(TemperatureBaseModel):
    outputs: list[TemperaturePaperCycleOutput] = Field(default_factory=list)
    ledger: PaperExecutionLedger = Field(default_factory=PaperExecutionLedger)
    exposure: TemperatureExposureSnapshot


class TemperaturePaperScheduler:
    def __init__(
        self,
        *,
        runtime: TemperaturePaperRuntime,
        execution_backend=None,
        simulator: TemperaturePaperExecutionSimulator | None = None,
        execution_journal_store: FileExecutionJournalStore | None = None,
        exposure_builder: TemperatureExposureBuilder | None = None,
        maintenance_service: TemperatureInventoryMaintenanceService | None = None,
    ) -> None:
        self._runtime = runtime
        self._execution_backend = execution_backend or simulator
        self._execution_journal_store = execution_journal_store
        self._exposure_builder = exposure_builder or TemperatureExposureBuilder()
        self._maintenance_service = maintenance_service or TemperatureInventoryMaintenanceService()

    def run_batch(
        self,
        *,
        run: TemperatureRun,
        cycle_inputs: list[TemperaturePaperCycleInput],
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        alpha: TemperatureAlphaConfig | None = None,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        risk: TemperatureRiskConfig,
        forecast: TemperatureForecastConfig,
        now: datetime,
        ledger: PaperExecutionLedger | None = None,
    ) -> TemperaturePaperBatchResult:
        working_ledger = ledger.model_copy(deep=True) if ledger is not None else PaperExecutionLedger()
        working_exposure = exposure.model_copy(deep=True)
        outputs: list[TemperaturePaperCycleOutput] = []
        ordered_inputs = sorted(
            cycle_inputs,
            key=lambda item: (
                item.event.city_key,
                item.event.target_date.isoformat(),
                item.event.market_event_id,
            ),
        )
        market_registry: dict[str, TemperatureMarketEvent] = {
            cycle_input.event.market_event_id: cycle_input.event
            for cycle_input in ordered_inputs
        }
        for cycle_input in ordered_inputs:
            pre_cycle_ledger = working_ledger.model_copy(deep=True)
            cycle_result, pricing_snapshot, cycle_summary = self._runtime.run_entry_cycle(
                run=run,
                event=cycle_input.event,
                distribution=cycle_input.distribution,
                forecast_snapshot=cycle_input.forecast_snapshot,
                city_profile=cycle_input.city_profile,
                allow_buy_yes=cycle_input.allow_buy_yes,
                allow_buy_no=cycle_input.allow_buy_no,
                allowed_token_ids=cycle_input.allowed_token_ids,
                same_day_no_anchor_state=cycle_input.same_day_no_anchor_state,
                next_day_no_anchor_state=cycle_input.next_day_no_anchor_state,
                exposure=working_exposure.model_copy(deep=True),
                kill_switch=kill_switch,
                alpha=alpha,
                pricing=pricing,
                execution=execution,
                risk=risk,
                forecast=forecast,
                now=now,
                fee_rate_bps=cycle_input.fee_rate_bps,
                remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                breakout_only=cycle_input.breakout_only,
                breakout_signal_types=cycle_input.breakout_signal_types,
            )
            maintenance_result = (
                TemperatureMaintenanceCycleResult()
                if cycle_input.skip_inventory_maintenance
                else self._maintenance_service.review_event(
                    event=cycle_input.event,
                    fair_values=cycle_result.fair_values,
                    forecast_snapshot=cycle_input.forecast_snapshot,
                    ledger=pre_cycle_ledger,
                    execution=execution,
                    now=now,
                    configured_order_shares=risk.order_shares,
                    remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                    cancel_stale_next_day_buy_no_orders=(
                        cycle_result.next_day_no_anchor_shift_confirmed
                        or (
                            cycle_result.next_day_no_anchor_state is not None
                            and cycle_result.next_day_no_anchor_state.pending_predicted_bucket
                            is not None
                        )
                    ),
                )
            )
            execution_result = None
            approved_side_by_candidate_id = {
                approved.envelope.candidate.candidate_id: approved.envelope.candidate.side
                for approved in cycle_result.risk_batch.approved
            }
            maintenance_position_activity_tokens = {
                intent.token_id
                for intent in maintenance_result.execution_intents
                if intent.position_id is not None
                and (
                    intent.order_id is not None
                    or intent.action is ExecutionIntentAction.EXIT
                )
            }
            executable_entry_intents = (
                [
                    intent
                    for intent in cycle_result.execution_intents
                    if approved_side_by_candidate_id.get(intent.candidate_id or "") == "buy_no"
                    and (
                        not is_ordinary_entry_reason(intent.reason)
                        or intent.token_id not in maintenance_position_activity_tokens
                    )
                    and (
                        not cycle_input.maintenance_only
                        or (
                            cycle_input.allow_ordinary_buy_no_entry_during_maintenance
                            and is_ordinary_entry_reason(intent.reason)
                        )
                    )
                ]
            )
            combined_intents: list[ExecutionIntent] = (
                list(maintenance_result.execution_intents) + executable_entry_intents
            )
            if self._execution_backend is not None and combined_intents:
                fair_values_by_token = {
                    fair_value.token_id: fair_value for fair_value in cycle_result.fair_values
                }
                fair_values_by_token.update(
                    {
                        fair_value.token_id: fair_value
                        for fair_value in maintenance_result.supplemental_fair_values
                    }
                )
                execution_result = self._execution_backend.execute_batch(
                    intents=combined_intents,
                    buckets_by_token=build_tradable_bucket_map(cycle_input.event.buckets),
                    fair_values_by_token=fair_values_by_token,
                    distribution_id=cycle_input.distribution.distribution_id,
                    now=now,
                    ledger=working_ledger,
                    journal_store=self._execution_journal_store,
                )
                working_ledger = execution_result.ledger
                working_exposure = self._exposure_builder.from_ledger(
                    ledger=working_ledger,
                    events=list(market_registry.values()),
                    previous=working_exposure,
                )
            outputs.append(
                TemperaturePaperCycleOutput(
                    cycle_input=cycle_input,
                    cycle_result=cycle_result,
                    pricing_snapshot=pricing_snapshot,
                    cycle_summary=cycle_summary,
                    maintenance_result=maintenance_result,
                    execution_result=execution_result,
                )
            )

        return TemperaturePaperBatchResult(
            outputs=outputs,
            ledger=working_ledger,
            exposure=working_exposure,
        )
