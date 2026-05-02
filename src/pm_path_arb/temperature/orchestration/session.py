from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.execution import (
    PaperExecutionLedger,
    PaperFillModel,
    TemperaturePaperExecutionSimulator,
)
from pm_path_arb.temperature.models import (
    TemperatureMarketEvent,
    TemperatureSameDayNoAnchorState,
    TemperatureRun,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.cities import TemperatureCityProfile
from pm_path_arb.temperature.orchestration.preparation import TemperatureForecastCycleBuilder
from pm_path_arb.temperature.orchestration.selection import TemperatureTopKSelectionService
from pm_path_arb.temperature.orchestration.scheduler import (
    TemperaturePaperBatchResult,
    TemperaturePaperCycleInput,
    TemperaturePaperScheduler,
)
from pm_path_arb.temperature.orchestration.runtime import TemperaturePaperRuntime
from pm_path_arb.temperature.persistence import FileDecisionLogStore, FileExecutionJournalStore
from pm_path_arb.temperature.replay.dataset import FileTemperatureReplayDataset
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import TemperatureRuntimeMode


_LIVE_FORECAST_BUILD_MAX_WORKERS = 8


def _merge_count_maps(*count_maps: dict[str, int] | None) -> dict[str, int]:
    merged: dict[str, int] = {}
    for count_map in count_maps:
        if not count_map:
            continue
        for key, value in count_map.items():
            if value <= 0:
                continue
            merged[key] = merged.get(key, 0) + value
    return merged


class TemperaturePaperSessionResult(TemperatureBaseModel):
    run: TemperatureRun
    batch_result: TemperaturePaperBatchResult
    step_results: list[TemperaturePaperBatchResult] = Field(default_factory=list)
    replay_dataset_path: Path | None = None
    same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] = Field(default_factory=dict)
    ordinary_buy_no_path_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_counts: dict[str, int] = Field(default_factory=dict)
    pre_breakout_paper_counts: dict[str, int] = Field(default_factory=dict)
    high_anchor_correction_paper_counts: dict[str, int] = Field(default_factory=dict)


class TemperaturePaperSessionStep(TemperatureBaseModel):
    at: datetime
    cycle_inputs: list[TemperaturePaperCycleInput]


class TemperaturePaperTimelinePlanner:
    def build_t1_steps(
        self,
        *,
        cycle_inputs: list[TemperaturePaperCycleInput],
        started_at: datetime,
        t1_seconds: int,
        step_count: int,
    ) -> list[TemperaturePaperSessionStep]:
        if step_count < 1:
            raise ValueError("t1 step_count must be >= 1")
        if t1_seconds < 1:
            raise ValueError("t1_seconds must be >= 1")

        steps: list[TemperaturePaperSessionStep] = []
        for step_index in range(step_count):
            step_at = started_at + timedelta(seconds=t1_seconds * step_index)
            step_cycle_inputs = [
                cycle_input.model_copy(
                    update={
                        "remaining_t1_cycles": (
                            None
                            if cycle_input.remaining_t1_cycles is None
                            else max(cycle_input.remaining_t1_cycles - step_index, 0)
                        )
                    }
                )
                for cycle_input in cycle_inputs
            ]
            steps.append(
                TemperaturePaperSessionStep(
                    at=step_at,
                    cycle_inputs=step_cycle_inputs,
                )
            )
        return steps

    def build_t1_times(
        self,
        *,
        started_at: datetime,
        t1_seconds: int,
        step_count: int,
    ) -> list[datetime]:
        if step_count < 1:
            raise ValueError("t1 step_count must be >= 1")
        if t1_seconds < 1:
            raise ValueError("t1_seconds must be >= 1")
        return [
            started_at + timedelta(seconds=t1_seconds * step_index)
            for step_index in range(step_count)
        ]


class TemperaturePaperSessionService:
    def __init__(
        self,
        *,
        runtime: TemperaturePaperRuntime | None = None,
        replay_dataset_store: FileTemperatureReplayDataset | None = None,
        decision_log_store: FileDecisionLogStore | None = None,
        execution_journal_store: FileExecutionJournalStore | None = None,
        fill_model: PaperFillModel = PaperFillModel.TOP_OF_BOOK,
        execution_backend=None,
        timeline_planner: TemperaturePaperTimelinePlanner | None = None,
        forecast_cycle_builder: TemperatureForecastCycleBuilder | None = None,
        top_k_selection_service: TemperatureTopKSelectionService | None = None,
    ) -> None:
        self._decision_log_store = decision_log_store
        self._execution_journal_store = execution_journal_store
        self._replay_dataset_store = replay_dataset_store
        self._runtime = runtime or TemperaturePaperRuntime(decision_log_store=decision_log_store)
        self._timeline_planner = timeline_planner or TemperaturePaperTimelinePlanner()
        self._forecast_cycle_builder = forecast_cycle_builder
        self._top_k_selection_service = top_k_selection_service or TemperatureTopKSelectionService()
        resolved_execution_backend = execution_backend or TemperaturePaperExecutionSimulator(
            fill_model=fill_model
        )
        self._scheduler = TemperaturePaperScheduler(
            runtime=self._runtime,
            execution_backend=resolved_execution_backend,
            execution_journal_store=execution_journal_store,
        )

    @staticmethod
    def _normalize_city_name(city_name: str) -> str:
        return " ".join(str(city_name).split()).casefold()

    def run_session(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        cycle_inputs: list[TemperaturePaperCycleInput],
        now: datetime,
        run_id: str | None = None,
        export_replay_dataset: bool = True,
        initial_ledger: PaperExecutionLedger | None = None,
        initial_exposure: TemperatureExposureSnapshot | None = None,
        initial_same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] | None = None,
        apply_top_k_selection: bool = True,
    ) -> TemperaturePaperSessionResult:
        return self.run_timeline(
            strategy_config=strategy_config,
            steps=[TemperaturePaperSessionStep(at=now, cycle_inputs=cycle_inputs)],
            run_id=run_id,
            export_replay_dataset=export_replay_dataset,
            initial_ledger=initial_ledger,
            initial_exposure=initial_exposure,
            initial_same_day_no_anchor_states=initial_same_day_no_anchor_states,
            apply_top_k_selection=apply_top_k_selection,
        )

    def run_t1_session(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        cycle_inputs: list[TemperaturePaperCycleInput],
        now: datetime,
        step_count: int,
        run_id: str | None = None,
        export_replay_dataset: bool = True,
        initial_ledger: PaperExecutionLedger | None = None,
        initial_exposure: TemperatureExposureSnapshot | None = None,
        initial_same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] | None = None,
        apply_top_k_selection: bool = True,
    ) -> TemperaturePaperSessionResult:
        steps = self._timeline_planner.build_t1_steps(
            cycle_inputs=cycle_inputs,
            started_at=now,
            t1_seconds=strategy_config.execution.t1_seconds,
            step_count=step_count,
        )
        return self.run_timeline(
            strategy_config=strategy_config,
            steps=steps,
            run_id=run_id,
            export_replay_dataset=export_replay_dataset,
            initial_ledger=initial_ledger,
            initial_exposure=initial_exposure,
            initial_same_day_no_anchor_states=initial_same_day_no_anchor_states,
            apply_top_k_selection=apply_top_k_selection,
        )

    def run_forecast_t1_session(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        events: list[TemperatureMarketEvent],
        cities_by_key: dict[str, TemperatureCityProfile],
        now: datetime,
        step_count: int,
        run_id: str | None = None,
        export_replay_dataset: bool = True,
        remaining_t1_cycles_by_event: dict[str, int] | None = None,
        initial_ledger: PaperExecutionLedger | None = None,
        initial_exposure: TemperatureExposureSnapshot | None = None,
        initial_same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] | None = None,
        apply_top_k_selection: bool = True,
    ) -> TemperaturePaperSessionResult:
        if self._forecast_cycle_builder is None:
            raise ValueError("forecast_cycle_builder is required for forecast-driven sessions")

        steps = self.build_forecast_t1_steps(
            strategy_config=strategy_config,
            events=events,
            cities_by_key=cities_by_key,
            now=now,
            step_count=step_count,
            remaining_t1_cycles_by_event=remaining_t1_cycles_by_event,
        )
        return self.run_timeline(
            strategy_config=strategy_config,
            steps=steps,
            run_id=run_id,
            export_replay_dataset=export_replay_dataset,
            initial_ledger=initial_ledger,
            initial_exposure=initial_exposure,
            initial_same_day_no_anchor_states=initial_same_day_no_anchor_states,
            apply_top_k_selection=apply_top_k_selection,
        )

    def build_forecast_t1_steps(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        events: list[TemperatureMarketEvent],
        cities_by_key: dict[str, TemperatureCityProfile],
        now: datetime,
        step_count: int,
        remaining_t1_cycles_by_event: dict[str, int] | None = None,
    ) -> list[TemperaturePaperSessionStep]:
        if self._forecast_cycle_builder is None:
            raise ValueError("forecast_cycle_builder is required for forecast-driven sessions")

        steps: list[TemperaturePaperSessionStep] = []
        for step_index, step_at in enumerate(
            self._timeline_planner.build_t1_times(
                started_at=now,
                t1_seconds=strategy_config.execution.t1_seconds,
                step_count=step_count,
            )
        ):
            step_remaining_cycles = None
            if remaining_t1_cycles_by_event is not None:
                step_remaining_cycles = {
                    event_id: max(remaining - step_index, 0)
                    for event_id, remaining in remaining_t1_cycles_by_event.items()
                }
            steps.append(
                TemperaturePaperSessionStep(
                    at=step_at,
                    cycle_inputs=[
                        self._annotate_cycle_input_strategy(
                            cycle_input=cycle_input,
                            strategy_config=strategy_config,
                            now=step_at,
                        )
                        for cycle_input in self._forecast_cycle_builder.build_cycle_inputs(
                            events=events,
                            cities_by_key=cities_by_key,
                            forecast=strategy_config.forecast,
                            now=step_at,
                            remaining_t1_cycles_by_event=step_remaining_cycles,
                            require_primary_ensemble=strategy_config.execution.buy_yes,
                            include_primary_provider_audit=(
                                strategy_config.execution.buy_no
                                and not strategy_config.execution.buy_yes
                            ),
                            max_workers=_forecast_build_max_workers(
                                strategy_config=strategy_config,
                                event_count=len(events),
                            ),
                        )
                    ],
                )
            )
        return steps

    def run_timeline(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        steps: list[TemperaturePaperSessionStep],
        run_id: str | None = None,
        export_replay_dataset: bool = True,
        initial_ledger: PaperExecutionLedger | None = None,
        initial_exposure: TemperatureExposureSnapshot | None = None,
        initial_same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] | None = None,
        apply_top_k_selection: bool = True,
    ) -> TemperaturePaperSessionResult:
        if not steps:
            raise ValueError("paper session timeline requires at least one step")
        ordered_steps = sorted(steps, key=lambda item: item.at)
        active_city_keys = strategy_config.universe.target_cities or sorted(
            {
                cycle_input.event.city_key
                for step in ordered_steps
                for cycle_input in step.cycle_inputs
            }
        )
        run, _ = self._runtime.start(
            active_city_keys=active_city_keys,
            now=ordered_steps[0].at,
            run_id=run_id,
        )
        working_exposure = (
            initial_exposure.model_copy(deep=True)
            if initial_exposure is not None
            else TemperatureExposureSnapshot()
        )
        working_ledger = (
            initial_ledger.model_copy(deep=True)
            if initial_ledger is not None
            else None
        )
        working_same_day_no_anchor_states = {
            market_event_id: state.model_copy(deep=True)
            for market_event_id, state in (initial_same_day_no_anchor_states or {}).items()
        }
        step_results: list[TemperaturePaperBatchResult] = []
        ordinary_buy_no_path_counts: dict[str, int] = {}
        yes_band_paper_counts: dict[str, int] = {}
        pre_breakout_paper_counts: dict[str, int] = {}
        high_anchor_correction_paper_counts: dict[str, int] = {}
        for step in ordered_steps:
            effective_cycle_inputs = [
                self._annotate_cycle_input_strategy(
                    cycle_input=self._annotate_cycle_input_same_day_no_anchor(
                        cycle_input=cycle_input,
                        anchor_states=working_same_day_no_anchor_states,
                    ),
                    strategy_config=strategy_config,
                    now=step.at,
                )
                for cycle_input in step.cycle_inputs
            ]
            if apply_top_k_selection:
                (
                    selected_cycle_inputs,
                    _selected_scores,
                    selection_diagnostics,
                ) = self._top_k_selection_service.filter_cycle_inputs_with_diagnostics(
                    cycle_inputs=effective_cycle_inputs,
                    top_k=strategy_config.universe.global_top_k_buckets,
                    exposure=working_exposure,
                    kill_switch=TemperatureKillSwitchState(),
                    alpha=strategy_config.alpha,
                    pricing=strategy_config.pricing,
                    execution=strategy_config.execution,
                    risk=strategy_config.risk,
                    forecast=strategy_config.forecast,
                    now=step.at,
                )
                ordinary_buy_no_path_counts = _merge_count_maps(
                    ordinary_buy_no_path_counts,
                    selection_diagnostics,
                )
            else:
                selected_cycle_inputs = effective_cycle_inputs
                ordinary_buy_no_path_counts = _merge_count_maps(
                    ordinary_buy_no_path_counts,
                    self._build_unfiltered_selection_diagnostics(
                        cycle_inputs=effective_cycle_inputs,
                    ),
                )
            batch_result = self._scheduler.run_batch(
                run=run,
                cycle_inputs=selected_cycle_inputs,
                exposure=working_exposure,
                kill_switch=TemperatureKillSwitchState(),
                alpha=strategy_config.alpha,
                pricing=strategy_config.pricing,
                execution=strategy_config.execution,
                risk=strategy_config.risk,
                forecast=strategy_config.forecast,
                now=step.at,
                ledger=working_ledger,
            )
            step_results.append(batch_result)
            ordinary_buy_no_path_counts = _merge_count_maps(
                ordinary_buy_no_path_counts,
                batch_result.ordinary_buy_no_path_counts,
            )
            yes_band_paper_counts = _merge_count_maps(
                yes_band_paper_counts,
                batch_result.yes_band_paper_counts,
            )
            pre_breakout_paper_counts = _merge_count_maps(
                pre_breakout_paper_counts,
                batch_result.pre_breakout_paper_counts,
            )
            high_anchor_correction_paper_counts = _merge_count_maps(
                high_anchor_correction_paper_counts,
                batch_result.high_anchor_correction_paper_counts,
            )
            working_exposure = batch_result.exposure
            working_ledger = batch_result.ledger
            working_same_day_no_anchor_states = self._merge_same_day_no_anchor_states(
                current=working_same_day_no_anchor_states,
                batch_result=batch_result,
            )
        stopped_run, _ = self._runtime.stop(run)
        final_batch_result = TemperaturePaperBatchResult(
            outputs=[output for result in step_results for output in result.outputs],
            ledger=working_ledger or PaperExecutionLedger(),
            exposure=working_exposure,
            ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
            yes_band_paper_counts=yes_band_paper_counts,
            pre_breakout_paper_counts=pre_breakout_paper_counts,
            high_anchor_correction_paper_counts=high_anchor_correction_paper_counts,
        )

        replay_dataset_path = None
        if export_replay_dataset and self._replay_dataset_store is not None:
            replay_dataset_path = self._replay_dataset_store.export_batch(
                run=run,
                strategy_config=strategy_config,
                batch_result=final_batch_result,
                decision_log_store=self._decision_log_store,
                execution_journal_store=self._execution_journal_store,
            )

        return TemperaturePaperSessionResult(
            run=stopped_run,
            batch_result=final_batch_result,
            step_results=step_results,
            replay_dataset_path=replay_dataset_path,
            same_day_no_anchor_states=working_same_day_no_anchor_states,
            ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
            yes_band_paper_counts=yes_band_paper_counts,
            pre_breakout_paper_counts=pre_breakout_paper_counts,
            high_anchor_correction_paper_counts=high_anchor_correction_paper_counts,
        )

    @staticmethod
    def _annotate_cycle_input_strategy(
        *,
        cycle_input: TemperaturePaperCycleInput,
        strategy_config: TemperatureStrategyConfig,
        now: datetime,
    ) -> TemperaturePaperCycleInput:
        local_today = now.astimezone(ZoneInfo(cycle_input.event.timezone)).date()
        days_ahead = (cycle_input.event.target_date - local_today).days
        allow_buy_yes = strategy_config.execution.buy_yes and days_ahead == 0
        allow_buy_no = strategy_config.execution.buy_no and days_ahead == 0
        blacklisted_city_names = {
            TemperaturePaperSessionService._normalize_city_name(city_name)
            for city_name in strategy_config.universe.blacklist_cities
        }
        city_is_blacklisted = (
            TemperaturePaperSessionService._normalize_city_name(cycle_input.event.city_key)
            in blacklisted_city_names
        )
        if cycle_input.breakout_only:
            allow_buy_yes = False
            allow_buy_no = strategy_config.execution.buy_no and days_ahead == 0
        if city_is_blacklisted:
            allow_buy_yes = False
            allow_buy_no = False
        return cycle_input.model_copy(
            update={
                "allow_buy_yes": allow_buy_yes,
                "allow_buy_no": allow_buy_no,
            }
        )

    @staticmethod
    def _annotate_cycle_input_same_day_no_anchor(
        *,
        cycle_input: TemperaturePaperCycleInput,
        anchor_states: dict[str, TemperatureSameDayNoAnchorState],
    ) -> TemperaturePaperCycleInput:
        return cycle_input.model_copy(
            update={
                "same_day_no_anchor_state": anchor_states.get(cycle_input.event.market_event_id)
            }
        )

    @staticmethod
    def _build_unfiltered_selection_diagnostics(
        *,
        cycle_inputs: list[TemperaturePaperCycleInput],
    ) -> dict[str, int]:
        diagnostics: dict[str, int] = {}
        for cycle_input in cycle_inputs:
            diagnostics["selection_input"] = diagnostics.get("selection_input", 0) + 1
            diagnostics["selection_selected_input"] = (
                diagnostics.get("selection_selected_input", 0) + 1
            )
            if cycle_input.breakout_only:
                diagnostics["selection_breakout_only_input"] = (
                    diagnostics.get("selection_breakout_only_input", 0) + 1
                )
            elif cycle_input.allow_buy_no:
                diagnostics["selection_ordinary_buy_no_input"] = (
                    diagnostics.get("selection_ordinary_buy_no_input", 0) + 1
                )
                diagnostics["selection_selected_ordinary_buy_no_input"] = (
                    diagnostics.get("selection_selected_ordinary_buy_no_input", 0) + 1
                )
        return diagnostics

    @staticmethod
    def _merge_same_day_no_anchor_states(
        *,
        current: dict[str, TemperatureSameDayNoAnchorState],
        batch_result: TemperaturePaperBatchResult,
    ) -> dict[str, TemperatureSameDayNoAnchorState]:
        merged = {
            market_event_id: state.model_copy(deep=True)
            for market_event_id, state in current.items()
        }
        for output in batch_result.outputs:
            state = output.cycle_result.same_day_no_anchor_state
            if state is None:
                continue
            merged[output.cycle_input.event.market_event_id] = state.model_copy(deep=True)
        return merged


def _forecast_build_max_workers(
    *,
    strategy_config: TemperatureStrategyConfig,
    event_count: int,
) -> int | None:
    if event_count <= 1:
        return None
    if strategy_config.runtime.mode is not TemperatureRuntimeMode.LIVE:
        return None
    return min(_LIVE_FORECAST_BUILD_MAX_WORKERS, event_count)
