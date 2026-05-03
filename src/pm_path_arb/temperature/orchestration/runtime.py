from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from pm_path_arb.state_machines.temperature_sm import TemperatureRunStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.models import (
    CycleSummaryRecord,
    ForecastSnapshot,
    PricingSnapshot,
    TemperatureSameDayNoAnchorState,
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperatureRun,
)
from pm_path_arb.temperature.orchestration.cycle import (
    TemperatureEntryCycleResult,
    TemperatureEntryCycleService,
)
from pm_path_arb.temperature.persistence import (
    FileDecisionLogStore,
    FileTemperatureRunStateStore,
    FileTemperatureSnapshotStore,
    build_decision_log_record,
)
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import TemperatureAlphaStatus, TemperatureRunState, TemperatureRuntimeMode


class TemperatureRuntimeController:
    def __init__(self, machine: TemperatureRunStateMachine | None = None) -> None:
        self._machine = machine or TemperatureRunStateMachine()

    def start(
        self,
        *,
        mode: TemperatureRuntimeMode,
        active_city_keys: list[str],
        now: datetime,
        run_id: str | None = None,
    ) -> tuple[TemperatureRun, list[StateTransitionRecord]]:
        run = TemperatureRun(
            run_id=run_id or f"temperature-{uuid4().hex[:12]}",
            mode=mode,
            status=TemperatureRunState.BOOTSTRAPPING,
            active_city_keys=active_city_keys,
            started_at=now,
            updated_at=now,
        )
        run, record = self._machine.transition(run, TemperatureRunState.READY, "bootstrap_complete")
        return run, [record]

    def transition(
        self,
        run: TemperatureRun,
        *,
        to_state: TemperatureRunState,
        trigger: str,
        reason: str | None = None,
        payload: dict | None = None,
    ) -> tuple[TemperatureRun, list[StateTransitionRecord]]:
        updated, record = self._machine.transition(
            run,
            to_state,
            trigger=trigger,
            reason=reason,
            payload=payload,
        )
        return updated, [record]


class TemperaturePaperRuntime:
    def __init__(
        self,
        *,
        mode: TemperatureRuntimeMode = TemperatureRuntimeMode.PAPER,
        cycle_service: TemperatureEntryCycleService | None = None,
        decision_log_store: FileDecisionLogStore | None = None,
        run_state_store: FileTemperatureRunStateStore | None = None,
        snapshot_store: FileTemperatureSnapshotStore | None = None,
        controller: TemperatureRuntimeController | None = None,
    ) -> None:
        self._mode = mode
        self._cycle_service = cycle_service or TemperatureEntryCycleService()
        self._decision_log_store = decision_log_store
        self._run_state_store = run_state_store
        self._snapshot_store = snapshot_store
        self._controller = controller or TemperatureRuntimeController()

    def start(
        self,
        *,
        active_city_keys: list[str],
        now: datetime,
        run_id: str | None = None,
    ) -> tuple[TemperatureRun, list[StateTransitionRecord]]:
        run, records = self._controller.start(
            mode=self._mode,
            active_city_keys=active_city_keys,
            now=now,
            run_id=run_id,
        )
        self._persist_run(run, records)
        return run, records

    def run_entry_cycle(
        self,
        *,
        run: TemperatureRun,
        event: TemperatureMarketEvent,
        distribution: TemperatureDistribution,
        forecast_snapshot: ForecastSnapshot,
        city_profile: TemperatureCityProfile | None = None,
        allow_buy_yes: bool = True,
        allow_buy_no: bool = True,
        allowed_token_ids: tuple[str, ...] | None = None,
        same_day_no_anchor_state: TemperatureSameDayNoAnchorState | None = None,
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        alpha: TemperatureAlphaConfig | None = None,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        risk: TemperatureRiskConfig,
        forecast: TemperatureForecastConfig,
        now: datetime,
        fee_rate_bps=None,
        remaining_t1_cycles: int | None = None,
        breakout_only: bool = False,
        breakout_signal_types: tuple[str, ...] | None = None,
    ) -> tuple[TemperatureEntryCycleResult, PricingSnapshot, CycleSummaryRecord]:
        result = self._cycle_service.evaluate_event(
            event=event,
            distribution=distribution,
            forecast_snapshot=forecast_snapshot,
            city_profile=city_profile,
            allow_buy_yes=allow_buy_yes,
            allow_buy_no=allow_buy_no,
            allowed_token_ids=allowed_token_ids,
            same_day_no_anchor_state=same_day_no_anchor_state,
            exposure=exposure,
            kill_switch=kill_switch,
            alpha=alpha,
            pricing=pricing,
            execution=execution,
            risk=risk,
            forecast=forecast,
            now=now,
            fee_rate_bps=fee_rate_bps or 0,
            remaining_t1_cycles=remaining_t1_cycles,
            breakout_only=breakout_only,
            breakout_signal_types=breakout_signal_types,
        )
        pricing_distribution_id = distribution.distribution_id
        if (
            result.alpha_result is not None
            and result.alpha_result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
        ):
            pricing_distribution_id = result.alpha_result.corrected_distribution_id
        pricing_snapshot = PricingSnapshot(
            snapshot_id=f"pricing:{event.market_event_id}:{now.isoformat()}",
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            target_date=event.target_date,
            forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
            distribution_id=pricing_distribution_id,
            fair_values=result.fair_values,
            created_at=now,
        )
        summary = CycleSummaryRecord(
            summary_id=f"cycle:{run.run_id}:{event.market_event_id}:{now.isoformat()}",
            run_id=run.run_id,
            mode=run.mode,
            city_key=event.city_key,
            target_date=event.target_date,
            market_event_id=event.market_event_id,
            forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
            distribution_id=distribution.distribution_id,
            fair_value_count=len(result.fair_values),
            candidate_count=len(result.candidate_envelopes),
            risk_approved_count=len(result.risk_batch.approved),
            intent_count=len(result.execution_intents),
            same_day_no_skip_counts=dict(result.same_day_no_skip_counts),
            yes_band_paper_counts=dict(result.yes_band_paper_counts),
            yes_band_paper_records=list(result.yes_band_paper_records),
            pre_breakout_paper_counts=dict(result.pre_breakout_paper_counts),
            pre_breakout_paper_records=list(result.pre_breakout_paper_records),
            high_anchor_correction_paper_counts=dict(result.high_anchor_correction_paper_counts),
            high_anchor_correction_paper_records=list(result.high_anchor_correction_paper_records),
            planned_candidate_ids=[candidate.candidate_id for candidate in result.planned_candidates],
            expired_candidate_ids=[candidate.candidate_id for candidate in result.expired_candidates],
            alpha_status=(None if result.alpha_result is None else result.alpha_result.alpha_status),
            baseline_distribution_id=(
                None if result.alpha_result is None else result.alpha_result.baseline_distribution_id
            ),
            corrected_distribution_id=(
                None if result.alpha_result is None else result.alpha_result.corrected_distribution_id
            ),
            top_scored_token_ids=[
                score.token_id for score in result.scored_opportunities[:3]
            ],
            created_at=now,
        )
        self._persist_cycle_artifacts(
            run=run,
            result=result,
            forecast_snapshot=forecast_snapshot,
            distribution=distribution,
            pricing_snapshot=pricing_snapshot,
            cycle_summary=summary,
        )
        return result, pricing_snapshot, summary

    def stop(self, run: TemperatureRun) -> tuple[TemperatureRun, list[StateTransitionRecord]]:
        stopped, records = self._controller.transition(
            run,
            to_state=TemperatureRunState.STOPPED,
            trigger="runtime_stop",
        )
        self._persist_run(stopped, records)
        return stopped, records

    def _persist_run(self, run: TemperatureRun, records: list[StateTransitionRecord]) -> None:
        if self._run_state_store is None:
            return
        self._run_state_store.save_run(run)
        for record in records:
            self._run_state_store.append_transition(record)

    def _persist_cycle_artifacts(
        self,
        *,
        run: TemperatureRun,
        result: TemperatureEntryCycleResult,
        forecast_snapshot: ForecastSnapshot,
        distribution: TemperatureDistribution,
        pricing_snapshot: PricingSnapshot,
        cycle_summary: CycleSummaryRecord,
    ) -> None:
        if self._snapshot_store is not None:
            self._snapshot_store.save_forecast_snapshot(forecast_snapshot)
            self._snapshot_store.save_distribution(distribution)
            if result.alpha_result is not None:
                self._snapshot_store.save_corrected_distribution(
                    result.alpha_result.corrected_distribution
                )
            self._snapshot_store.save_pricing_snapshot(pricing_snapshot)
            self._snapshot_store.save_cycle_summary(cycle_summary)
            if result.alpha_result is not None:
                self._snapshot_store.save_alpha_audit(
                    self._cycle_service.build_alpha_audit_record(
                        result=result.alpha_result,
                        run_id=run.run_id,
                        created_at=cycle_summary.created_at,
                    )
                )
        if self._decision_log_store is not None:
            self._append_cycle_decision_logs(
                run=run,
                result=result,
                forecast_snapshot=forecast_snapshot,
                distribution=distribution,
                pricing_snapshot=pricing_snapshot,
            )

    def _append_cycle_decision_logs(
        self,
        *,
        run: TemperatureRun,
        result: TemperatureEntryCycleResult,
        forecast_snapshot: ForecastSnapshot,
        distribution: TemperatureDistribution,
        pricing_snapshot: PricingSnapshot,
    ) -> None:
        for intent in result.execution_intents:
            candidate = next(
                (
                    planned
                    for planned in result.planned_candidates
                    if planned.candidate_id == intent.candidate_id
                ),
                None,
            )
            if candidate is None:
                candidate = next(
                    (
                        expired
                        for expired in result.expired_candidates
                        if expired.candidate_id == intent.candidate_id
                    ),
                    None,
                )
            if candidate is None or intent.candidate_id is None:
                continue
            record = build_decision_log_record(
                run_id=run.run_id,
                entity_type="candidate",
                entity_id=intent.candidate_id,
                city_key=candidate.city_key,
                target_date=candidate.target_date,
                token_id=candidate.token_id,
                decision_type="entry_cycle",
                inputs={
                    "forecast_snapshot_id": forecast_snapshot.forecast_snapshot_id,
                    "distribution_id": distribution.distribution_id,
                    "pricing_snapshot_id": pricing_snapshot.snapshot_id,
                    "market_price": str(candidate.market_price),
                    "fair_value": str(candidate.fair_value),
                    "ev_net": str(candidate.ev_net),
                },
                outputs={
                    "intent_action": intent.action.value,
                    "intent_reason": intent.reason,
                    "intent_price": str(intent.price) if intent.price is not None else None,
                    "intent_size": str(intent.size),
                },
                reasons=[intent.reason],
                state_before={"state": TemperatureRunState.READY.value, "candidate_state": "risk_approved"},
                state_after={"candidate_state": candidate.state.value},
                created_at=pricing_snapshot.created_at,
            )
            self._decision_log_store.append(record)
        for record in result.high_anchor_correction_paper_records:
            decision_record = build_decision_log_record(
                run_id=run.run_id,
                entity_type="anchor_audit",
                entity_id=record.record_id,
                city_key=record.city_key,
                target_date=record.target_date,
                decision_type="same_day_high_anchor_correction_paper",
                inputs={
                    "forecast_snapshot_id": forecast_snapshot.forecast_snapshot_id,
                    "distribution_id": distribution.distribution_id,
                    "pricing_snapshot_id": pricing_snapshot.snapshot_id,
                    "raw_wu_bucket": record.raw_wu_bucket,
                    "observed_high_bucket": record.observed_high_bucket,
                    "latest_observed_bucket": record.latest_observed_bucket,
                    "provider_highs": record.provider_highs,
                    "trend_direction": record.trend_direction,
                    "weather_supports_heating": record.weather_supports_heating,
                    "weather_suppresses_heating": record.weather_suppresses_heating,
                    "latest_raw_report": record.latest_raw_report,
                    "latest_cloud_cover_text": record.latest_cloud_cover_text,
                    "latest_wind_speed_kt": (
                        None if record.latest_wind_speed_kt is None else str(record.latest_wind_speed_kt)
                    ),
                    "latest_pressure_hpa": (
                        None if record.latest_pressure_hpa is None else str(record.latest_pressure_hpa)
                    ),
                },
                outputs={
                    "paper_only": False,
                    "applied_to_protected_anchor_buckets": True,
                    "runtime_effective_anchor_bucket": record.runtime_effective_anchor_bucket,
                    "corrected_anchor_bucket": record.corrected_anchor_bucket,
                    "runtime_protected_anchor_buckets": record.runtime_protected_anchor_buckets,
                    "simulated_protected_anchor_buckets": record.simulated_protected_anchor_buckets,
                    "simulated_extra_protected_bucket_labels": (
                        record.simulated_extra_protected_bucket_labels
                    ),
                    "upper_protection_extra_buckets": record.upper_protection_extra_buckets,
                    "would_extend_runtime_protection": record.would_extend_runtime_protection,
                    "confidence": str(record.confidence),
                },
                reasons=list(record.reason_codes),
                state_before={"protected_anchor_buckets": record.runtime_protected_anchor_buckets},
                state_after={
                    "paper_only": False,
                    "protected_anchor_buckets": record.simulated_protected_anchor_buckets,
                },
                created_at=pricing_snapshot.created_at,
            )
            self._decision_log_store.append(decision_record)


class TemperatureLiveRuntime(TemperaturePaperRuntime):
    def __init__(
        self,
        *,
        cycle_service: TemperatureEntryCycleService | None = None,
        decision_log_store: FileDecisionLogStore | None = None,
        run_state_store: FileTemperatureRunStateStore | None = None,
        snapshot_store: FileTemperatureSnapshotStore | None = None,
        controller: TemperatureRuntimeController | None = None,
    ) -> None:
        super().__init__(
            mode=TemperatureRuntimeMode.LIVE,
            cycle_service=cycle_service,
            decision_log_store=decision_log_store,
            run_state_store=run_state_store,
            snapshot_store=snapshot_store,
            controller=controller,
        )
