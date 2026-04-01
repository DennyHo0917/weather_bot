from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.state_machines.temperature_sm import CandidateStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.execution import TemperatureExecutionPlanner
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent, TradeCandidate
from pm_path_arb.temperature.models.forecasts import ForecastSnapshot, TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.pricing import BucketPricingContext, TemperatureFairValueService
from pm_path_arb.temperature.risk import (
    CandidateEnvelope,
    RiskEvaluationBatch,
    TemperatureCandidateSelector,
    TemperatureExposureSnapshot,
    TemperatureKillSwitchState,
    TemperatureRiskPolicyService,
)
from pm_path_arb.temperature.types import CandidateState, ProviderStatus


class TemperatureEntryCycleResult(TemperatureBaseModel):
    fair_values: list[BucketFairValue] = Field(default_factory=list)
    candidate_envelopes: list[CandidateEnvelope] = Field(default_factory=list)
    risk_batch: RiskEvaluationBatch
    execution_intents: list[ExecutionIntent] = Field(default_factory=list)
    planned_candidates: list[TradeCandidate] = Field(default_factory=list)
    expired_candidates: list[TradeCandidate] = Field(default_factory=list)
    candidate_transitions: list[StateTransitionRecord] = Field(default_factory=list)


class TemperatureEntryCycleService:
    def __init__(
        self,
        *,
        fair_value_service: TemperatureFairValueService | None = None,
        candidate_selector: TemperatureCandidateSelector | None = None,
        risk_service: TemperatureRiskPolicyService | None = None,
        execution_planner: TemperatureExecutionPlanner | None = None,
    ) -> None:
        self._fair_value_service = fair_value_service or TemperatureFairValueService()
        self._candidate_selector = candidate_selector or TemperatureCandidateSelector()
        self._risk_service = risk_service or TemperatureRiskPolicyService()
        self._execution_planner = execution_planner or TemperatureExecutionPlanner()
        self._candidate_sm = CandidateStateMachine()

    def evaluate_event(
        self,
        *,
        event: TemperatureMarketEvent,
        distribution: TemperatureDistribution,
        forecast_snapshot: ForecastSnapshot,
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        risk: TemperatureRiskConfig,
        forecast: TemperatureForecastConfig,
        now: datetime,
        fee_rate_bps: Decimal = Decimal("0"),
        remaining_t1_cycles: int | None = None,
    ) -> TemperatureEntryCycleResult:
        included_provider_ids = [
            provider.provider_id
            for provider in forecast_snapshot.providers
            if provider.status in {ProviderStatus.SUCCESS, ProviderStatus.STALE}
        ]
        degraded_freshness = any(
            provider.status is ProviderStatus.STALE for provider in forecast_snapshot.providers
        )
        pricing_context = BucketPricingContext(
            provider_ids=tuple(included_provider_ids),
            degraded_freshness=degraded_freshness,
            fee_rate_bps=fee_rate_bps,
        )
        fair_values = self._fair_value_service.price_event(
            buckets=event.buckets,
            distribution=distribution,
            pricing=pricing,
            execution=execution,
            context=pricing_context,
        )
        candidate_envelopes = self._candidate_selector.build_candidates(
            event=event,
            fair_values=fair_values,
            forecast_snapshot=forecast_snapshot,
        )
        risk_batch = self._risk_service.evaluate_candidates(
            candidates=candidate_envelopes,
            exposure=exposure,
            risk=risk,
            execution=execution,
            forecast=forecast,
            forecast_snapshot=forecast_snapshot,
            kill_switch=kill_switch,
            now=now,
        )

        execution_intents: list[ExecutionIntent] = []
        planned_candidates: list[TradeCandidate] = []
        expired_candidates: list[TradeCandidate] = []
        transitions: list[StateTransitionRecord] = []

        for approved in risk_batch.approved:
            intent = self._execution_planner.build_entry_intent(
                approved=approved,
                execution=execution,
                now=now,
                remaining_t1_cycles=remaining_t1_cycles,
            )
            execution_intents.append(intent)
            candidate = approved.envelope.candidate
            if intent.action.value == "create":
                transitioned, record = self._candidate_sm.transition(
                    candidate,
                    CandidateState.EXECUTION_PLANNED,
                    "entry_quote_built",
                    reason=intent.reason,
                )
                planned_candidates.append(transitioned)
                transitions.append(record)
            else:
                transitioned, record = self._candidate_sm.transition(
                    candidate,
                    CandidateState.EXPIRED,
                    "entry_quote_unavailable",
                    reason=intent.reason,
                )
                expired_candidates.append(transitioned)
                transitions.append(record)

        return TemperatureEntryCycleResult(
            fair_values=fair_values,
            candidate_envelopes=candidate_envelopes,
            risk_batch=risk_batch,
            execution_intents=execution_intents,
            planned_candidates=planned_candidates,
            expired_candidates=expired_candidates,
            candidate_transitions=transitions,
        )
