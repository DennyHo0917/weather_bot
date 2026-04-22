from __future__ import annotations

from datetime import datetime, time

from pm_path_arb.temperature.alpha import ScoredTemperatureOpportunity
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.models.markets import build_tradable_bucket_map
from pm_path_arb.temperature.orchestration.cycle import TemperatureEntryCycleService
from pm_path_arb.temperature.orchestration.scheduler import TemperaturePaperCycleInput
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState

_FORCED_BUY_NO_DECISION_REASONS = {
    "same_day_prediction_outside_range_no",
    "official_new_high_invalidated_lower_exact_bucket",
}


def _should_force_keep_buy_no(candidate: object) -> bool:
    return (
        getattr(candidate, "side", None) == "buy_no"
        and getattr(candidate, "decision_reason", None) in _FORCED_BUY_NO_DECISION_REASONS
    )


class TemperatureTopKSelectionService:
    def __init__(
        self,
        *,
        preview_cycle_service: TemperatureEntryCycleService | None = None,
    ) -> None:
        self._preview_cycle_service = preview_cycle_service or TemperatureEntryCycleService()

    def filter_cycle_inputs(
        self,
        *,
        cycle_inputs: list[TemperaturePaperCycleInput],
        top_k: int,
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        alpha: TemperatureAlphaConfig | None,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        risk: TemperatureRiskConfig,
        forecast: TemperatureForecastConfig,
        now: datetime,
        same_day_buy_no_start_local_time: time = time(hour=3),
        same_day_buy_no_start_local_time_by_city: dict[str, time] | None = None,
    ) -> tuple[list[TemperaturePaperCycleInput], list[ScoredTemperatureOpportunity]]:
        if top_k < 1 or not cycle_inputs:
            return [], []

        scored_candidates: list[ScoredTemperatureOpportunity] = []
        forced_token_ids_by_event: dict[str, list[str]] = {}
        for cycle_input in cycle_inputs:
            preview = self._preview_cycle_service.evaluate_event(
                event=cycle_input.event,
                distribution=cycle_input.distribution,
                forecast_snapshot=cycle_input.forecast_snapshot,
                city_profile=cycle_input.city_profile,
                allow_buy_yes=cycle_input.allow_buy_yes,
                allow_buy_no=cycle_input.allow_buy_no,
                exposure=exposure.model_copy(deep=True),
                kill_switch=kill_switch,
                same_day_no_anchor_state=cycle_input.same_day_no_anchor_state,
                alpha=alpha,
                pricing=pricing,
                execution=execution,
                risk=risk,
                forecast=forecast,
                now=now,
                same_day_buy_no_start_local_time=same_day_buy_no_start_local_time,
                same_day_buy_no_start_local_time_by_city=same_day_buy_no_start_local_time_by_city,
                fee_rate_bps=cycle_input.fee_rate_bps,
                remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                breakout_only=cycle_input.breakout_only,
                breakout_signal_types=cycle_input.breakout_signal_types,
            )
            approved_token_ids = {
                approved.envelope.candidate.token_id
                for approved in preview.risk_batch.approved
            }
            for approved in preview.risk_batch.approved:
                candidate = approved.envelope.candidate
                if _should_force_keep_buy_no(candidate):
                    forced_token_ids_by_event.setdefault(
                        cycle_input.event.market_event_id, []
                    ).append(candidate.token_id)
            for score in preview.scored_opportunities:
                if score.token_id not in approved_token_ids:
                    continue
                if score.entry_ev_net <= 0:
                    continue
                scored_candidates.append(score)

        ranked = sorted(
            scored_candidates,
            key=lambda score: (
                -score.final_score,
                -score.entry_ev_net,
                -score.confidence_score,
                -score.execution_score,
                score.market_event_id,
                score.token_id,
            ),
        )
        selected_scores = [
            score.model_copy(update={"global_rank": index})
            for index, score in enumerate(ranked[:top_k], start=1)
        ]

        allowed_token_ids_by_event: dict[str, list[str]] = {}
        for score in selected_scores:
            allowed_token_ids_by_event.setdefault(score.market_event_id, []).append(score.token_id)
        for market_event_id, token_ids in forced_token_ids_by_event.items():
            allowed = allowed_token_ids_by_event.setdefault(market_event_id, [])
            for token_id in token_ids:
                if token_id not in allowed:
                    allowed.append(token_id)

        filtered_cycle_inputs: list[TemperaturePaperCycleInput] = []
        for cycle_input in cycle_inputs:
            event_token_ids = set(build_tradable_bucket_map(cycle_input.event.buckets))
            has_existing_inventory = bool(
                event_token_ids & (exposure.open_order_token_ids | exposure.open_position_token_ids)
            )
            if cycle_input.event.market_event_id in allowed_token_ids_by_event:
                filtered_cycle_inputs.append(
                    cycle_input.model_copy(
                        update={
                            "allowed_token_ids": tuple(
                                allowed_token_ids_by_event[cycle_input.event.market_event_id]
                            )
                        }
                    )
                )
                continue
            if has_existing_inventory:
                filtered_cycle_inputs.append(
                    cycle_input.model_copy(update={"allowed_token_ids": ()})
                )
        return filtered_cycle_inputs, selected_scores
