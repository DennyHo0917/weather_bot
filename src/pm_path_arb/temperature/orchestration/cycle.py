from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.state_machines.temperature_sm import CandidateStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.alpha import (
    AlphaAuditRecord,
    AlphaComputationResult,
    ScoredTemperatureOpportunity,
    TemperatureAlphaService,
)
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.execution import TemperatureExecutionPlanner
from pm_path_arb.temperature.models import TemperatureCityProfile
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
from pm_path_arb.temperature.types import CandidateState, ProviderStatus, TemperatureAlphaStatus


class TemperatureEntryCycleResult(TemperatureBaseModel):
    alpha_result: AlphaComputationResult | None = None
    fair_values: list[BucketFairValue] = Field(default_factory=list)
    scored_opportunities: list[ScoredTemperatureOpportunity] = Field(default_factory=list)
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
        alpha_service: TemperatureAlphaService | None = None,
    ) -> None:
        self._fair_value_service = fair_value_service or TemperatureFairValueService()
        self._candidate_selector = candidate_selector or TemperatureCandidateSelector()
        self._risk_service = risk_service or TemperatureRiskPolicyService()
        self._execution_planner = execution_planner or TemperatureExecutionPlanner()
        self._alpha_service = alpha_service or TemperatureAlphaService()
        self._candidate_sm = CandidateStateMachine()

    def build_alpha_audit_record(
        self,
        *,
        result: AlphaComputationResult,
        run_id: str | None = None,
        created_at: datetime | None = None,
    ) -> AlphaAuditRecord:
        return self._alpha_service.build_audit_record(
            result=result,
            run_id=run_id,
            created_at=created_at,
        )

    def evaluate_event(
        self,
        *,
        event: TemperatureMarketEvent,
        distribution: TemperatureDistribution,
        forecast_snapshot: ForecastSnapshot,
        city_profile: TemperatureCityProfile | None = None,
        allowed_token_ids: tuple[str, ...] | None = None,
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        alpha: TemperatureAlphaConfig | None = None,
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
        alpha_result = self._alpha_service.build(
            event=event,
            forecast_snapshot=forecast_snapshot,
            baseline_distribution=distribution,
            city_profile=city_profile,
            alpha_config=alpha,
            generated_at=now,
        )
        active_distribution = (
            alpha_result.corrected_distribution
            if alpha_result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
            else distribution
        )
        fair_values = self._fair_value_service.price_event(
            buckets=event.buckets,
            distribution=active_distribution,
            pricing=pricing,
            execution=execution,
            context=pricing_context,
        )
        scored_opportunities = self._alpha_service.score_event(
            event=event,
            fair_values=fair_values,
            result=alpha_result,
            forecast_snapshot=forecast_snapshot,
            created_at=now,
        )
        candidate_envelopes = self._candidate_selector.build_candidates(
            event=event,
            fair_values=fair_values,
            forecast_snapshot=forecast_snapshot,
        )
        if allowed_token_ids is not None:
            allowed = set(allowed_token_ids)
            candidate_envelopes = [
                envelope
                for envelope in candidate_envelopes
                if envelope.candidate.token_id in allowed
            ]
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
            alpha_result=alpha_result,
            fair_values=fair_values,
            scored_opportunities=scored_opportunities,
            candidate_envelopes=candidate_envelopes,
            risk_batch=risk_batch,
            execution_intents=execution_intents,
            planned_candidates=planned_candidates,
            expired_candidates=expired_candidates,
            candidate_transitions=transitions,
        )
