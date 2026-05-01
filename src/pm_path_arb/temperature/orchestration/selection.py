from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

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


def _increment_count(counts: dict[str, int], key: str, amount: int = 1) -> None:
    if amount <= 0:
        return
    counts[key] = counts.get(key, 0) + amount


def _merge_prefixed_counts(
    target: dict[str, int],
    *,
    prefix: str,
    counts: dict[str, int],
) -> None:
    for key, amount in counts.items():
        _increment_count(target, f"{prefix}{key}", amount)


def _should_force_keep_buy_no(candidate: object) -> bool:
    return (
        getattr(candidate, "side", None) == "buy_no"
        and getattr(candidate, "decision_reason", None) in _FORCED_BUY_NO_DECISION_REASONS
    )


def _is_ordinary_buy_no_input(cycle_input: TemperaturePaperCycleInput) -> bool:
    return bool(cycle_input.allow_buy_no and not cycle_input.breakout_only)


def _buy_no_disabled_selection_reason(
    *,
    cycle_input: TemperaturePaperCycleInput,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> str:
    if not execution.buy_no:
        return "selection_config_buy_no_disabled"
    local_today = now.astimezone(ZoneInfo(cycle_input.event.timezone)).date()
    if cycle_input.event.target_date != local_today:
        return "selection_not_same_local_day"
    return "selection_allow_buy_no_false"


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
    ) -> tuple[list[TemperaturePaperCycleInput], list[ScoredTemperatureOpportunity]]:
        filtered_inputs, selected_scores, _diagnostics = self.filter_cycle_inputs_with_diagnostics(
            cycle_inputs=cycle_inputs,
            top_k=top_k,
            exposure=exposure,
            kill_switch=kill_switch,
            alpha=alpha,
            pricing=pricing,
            execution=execution,
            risk=risk,
            forecast=forecast,
            now=now,
        )
        return filtered_inputs, selected_scores

    def filter_cycle_inputs_with_diagnostics(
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
    ) -> tuple[list[TemperaturePaperCycleInput], list[ScoredTemperatureOpportunity], dict[str, int]]:
        diagnostics: dict[str, int] = {}
        if top_k < 1 or not cycle_inputs:
            if top_k < 1:
                _increment_count(diagnostics, "selection_top_k_disabled")
            if not cycle_inputs:
                _increment_count(diagnostics, "selection_input_empty")
            return [], [], diagnostics

        scored_candidates: list[ScoredTemperatureOpportunity] = []
        forced_token_ids_by_event: dict[str, list[str]] = {}
        forced_yes_band_paper_event_ids: set[str] = set()
        forced_pre_breakout_paper_event_ids: set[str] = set()
        for cycle_input in cycle_inputs:
            _increment_count(diagnostics, "selection_input")
            if cycle_input.breakout_only:
                _increment_count(diagnostics, "selection_breakout_only_input")
            elif cycle_input.allow_buy_no:
                _increment_count(diagnostics, "selection_ordinary_buy_no_input")
            else:
                _increment_count(
                    diagnostics,
                    _buy_no_disabled_selection_reason(
                        cycle_input=cycle_input,
                        execution=execution,
                        now=now,
                    ),
                )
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
                fee_rate_bps=cycle_input.fee_rate_bps,
                remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                breakout_only=cycle_input.breakout_only,
                breakout_signal_types=cycle_input.breakout_signal_types,
            )
            preview_skip_counts = getattr(preview, "same_day_no_skip_counts", {}) or {}
            _merge_prefixed_counts(
                diagnostics,
                prefix="selection_preview_skip_",
                counts=preview_skip_counts,
            )
            preview_yes_band_paper_counts = getattr(preview, "yes_band_paper_counts", {}) or {}
            _merge_prefixed_counts(
                diagnostics,
                prefix="selection_preview_",
                counts=preview_yes_band_paper_counts,
            )
            yes_band_paper_records = getattr(preview, "yes_band_paper_records", []) or []
            qualified_yes_band_paper_count = sum(
                1 for record in yes_band_paper_records if getattr(record, "qualified", False)
            )
            if qualified_yes_band_paper_count:
                forced_yes_band_paper_event_ids.add(cycle_input.event.market_event_id)
                _increment_count(
                    diagnostics,
                    "selection_forced_yes_band_paper_input",
                )
            preview_pre_breakout_paper_counts = getattr(preview, "pre_breakout_paper_counts", {}) or {}
            _merge_prefixed_counts(
                diagnostics,
                prefix="selection_preview_",
                counts=preview_pre_breakout_paper_counts,
            )
            pre_breakout_paper_records = getattr(preview, "pre_breakout_paper_records", []) or []
            qualified_pre_breakout_paper_count = sum(
                1 for record in pre_breakout_paper_records if getattr(record, "qualified", False)
            )
            if qualified_pre_breakout_paper_count:
                forced_pre_breakout_paper_event_ids.add(cycle_input.event.market_event_id)
                _increment_count(
                    diagnostics,
                    "selection_forced_pre_breakout_paper_input",
                )
            approved_token_ids = {
                approved.envelope.candidate.token_id
                for approved in preview.risk_batch.approved
            }
            candidate_envelopes = getattr(preview, "candidate_envelopes", []) or []
            buy_no_candidate_count = sum(
                1
                for envelope in candidate_envelopes
                if getattr(envelope.candidate, "side", None) == "buy_no"
            )
            buy_no_approved_count = sum(
                1
                for approved in preview.risk_batch.approved
                if getattr(approved.envelope.candidate, "side", None) == "buy_no"
            )
            _increment_count(diagnostics, "selection_preview_candidate", len(candidate_envelopes))
            _increment_count(diagnostics, "selection_preview_buy_no_candidate", buy_no_candidate_count)
            _increment_count(diagnostics, "selection_preview_risk_approved", len(preview.risk_batch.approved))
            _increment_count(diagnostics, "selection_preview_buy_no_approved", buy_no_approved_count)
            if (
                _is_ordinary_buy_no_input(cycle_input)
                and buy_no_candidate_count == 0
                and not preview_skip_counts
            ):
                _increment_count(diagnostics, "selection_preview_no_buy_no_candidate_without_skip")
            for approved in preview.risk_batch.approved:
                candidate = approved.envelope.candidate
                if _should_force_keep_buy_no(candidate):
                    forced_token_ids_by_event.setdefault(
                        cycle_input.event.market_event_id, []
                    ).append(candidate.token_id)
                    _increment_count(diagnostics, "selection_forced_buy_no_token")
            for score in preview.scored_opportunities:
                if score.token_id not in approved_token_ids:
                    continue
                if score.entry_ev_net <= 0:
                    _increment_count(diagnostics, "selection_score_non_positive_ev")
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
        _increment_count(diagnostics, "selection_scored_candidate", len(scored_candidates))
        _increment_count(diagnostics, "selection_selected_score", len(selected_scores))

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
                _increment_count(diagnostics, "selection_selected_input")
                if _is_ordinary_buy_no_input(cycle_input):
                    _increment_count(diagnostics, "selection_selected_ordinary_buy_no_input")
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
                _increment_count(diagnostics, "selection_kept_inventory_input")
                if _is_ordinary_buy_no_input(cycle_input):
                    _increment_count(diagnostics, "selection_kept_inventory_ordinary_buy_no_input")
                filtered_cycle_inputs.append(
                    cycle_input.model_copy(update={"allowed_token_ids": ()})
                )
                continue
            if cycle_input.event.market_event_id in forced_yes_band_paper_event_ids:
                _increment_count(diagnostics, "selection_kept_yes_band_paper_input")
                if _is_ordinary_buy_no_input(cycle_input):
                    _increment_count(diagnostics, "selection_kept_yes_band_paper_ordinary_buy_no_input")
                filtered_cycle_inputs.append(
                    cycle_input.model_copy(update={"allowed_token_ids": ()})
                )
                continue
            if cycle_input.event.market_event_id in forced_pre_breakout_paper_event_ids:
                _increment_count(diagnostics, "selection_kept_pre_breakout_paper_input")
                if _is_ordinary_buy_no_input(cycle_input):
                    _increment_count(diagnostics, "selection_kept_pre_breakout_paper_ordinary_buy_no_input")
                filtered_cycle_inputs.append(
                    cycle_input.model_copy(update={"allowed_token_ids": ()})
                )
                continue
            if _is_ordinary_buy_no_input(cycle_input):
                _increment_count(diagnostics, "selection_top_k_filtered_ordinary_buy_no_input")
        return filtered_cycle_inputs, selected_scores, diagnostics
