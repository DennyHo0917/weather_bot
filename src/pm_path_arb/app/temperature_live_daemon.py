from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import os
import threading
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.temperature_live_stack import TemperatureLiveStack, build_temperature_live_stack
from pm_path_arb.app.temperature_paper_daemon import (
    TemperaturePaperDaemonService as TemperatureLiveDaemonService,
)
from pm_path_arb.app.temperature_paper_daemon import (
    _FORECAST_CYCLE_INTERVAL_SECONDS,
    _HOURLY_CYCLE_INTERVAL_SECONDS,
    _build_catalog_warnings,
    _local_forecast_cycle_start,
    _build_maintenance_cycle_inputs,
    _local_hour_start,
    _seconds_until_next_forecast_cycle,
    TemperatureExecutionSummary,
    TemperatureIntentLogRow,
    build_temperature_execution_summary,
    daemon_report_json,
)
from pm_path_arb.common.errors import CycleStopRequestedError
from pm_path_arb.common.time import utc_now
from pm_path_arb.domain.entities.settlement import SettlementReport
from pm_path_arb.infra.notify import build_env_telegram_notifier
from pm_path_arb.infra.polymarket.parsing import parse_decimal
from pm_path_arb.marketdata.orderbooks import LocalOrderBookCache
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.forecast.observations import (
    _official_pullback_breakout_start_local_time,
)
from pm_path_arb.temperature.models import (
    OfficialObservationSnapshot,
    TemperatureCityProfile,
    TemperatureMarketEvent,
    TemperatureNextDayNoAnchorState,
    TemperatureSameDayNoAnchorState,
)
from pm_path_arb.temperature.orchestration import (
    TemperatureAutomationCityResult,
    TemperaturePaperCycleInput,
)
from pm_path_arb.temperature.risk import TemperatureExposureBuilder, TemperatureExposureSnapshot

_USDC_SCALE = Decimal("1000000")
_TOP_OF_FORECAST_CYCLE_GUARD_SECONDS = 60


def _resume_requested() -> bool:
    value = os.environ.get("TEMPERATURE_LIVE_DAEMON_RESUME")
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes"}


def _normalize_collateral_balance(payload: dict[str, object], value: object) -> Decimal:
    amount = parse_decimal(value)
    if isinstance(payload.get("allowances"), dict):
        text = str(value).strip()
        if text and text.lstrip("-").isdigit():
            return amount / _USDC_SCALE
    return amount


def _extract_collateral_balance(payload: object) -> Decimal | None:
    if not isinstance(payload, dict):
        return None
    for key in ("available", "balance", "balance_available", "available_balance"):
        value = payload.get(key)
        if value not in {None, ""}:
            return _normalize_collateral_balance(payload, value)
    return None


def _format_balance(value: Decimal | None) -> str:
    if value is None:
        return "未知"
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(int(normalized))
    return format(normalized, "f")


def _extract_positions_value(payload: object) -> Decimal | None:
    if not isinstance(payload, list) or not payload:
        return None
    first = payload[0]
    if not isinstance(first, dict):
        return None
    value = first.get("value")
    if value in (None, ""):
        return None
    return parse_decimal(value)


def _is_local_forecast_cycle_boundary(timestamp: datetime) -> bool:
    local_timestamp = timestamp.astimezone()
    return (
        local_timestamp.minute % 10 == 0
        and local_timestamp.second == 0
        and local_timestamp.microsecond == 0
    )


def _as_maintenance_watch_cycle_inputs(
    cycle_inputs: list[TemperaturePaperCycleInput],
) -> list[TemperaturePaperCycleInput]:
    return [
        cycle_input.model_copy(
            deep=True,
            update={
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            },
        )
        for cycle_input in cycle_inputs
    ]


def _filter_maintenance_watch_events(
    *,
    events: list[TemperatureMarketEvent],
    now: datetime,
    strategy_config,
) -> list[TemperatureMarketEvent]:
    max_days_ahead = strategy_config.universe.max_days_ahead
    filtered_events: list[TemperatureMarketEvent] = []
    for event in events:
        local_today = now.astimezone(ZoneInfo(event.timezone)).date()
        days_ahead = (event.target_date - local_today).days
        if days_ahead < 0:
            continue
        allow_buy_yes = strategy_config.execution.buy_yes and days_ahead <= max_days_ahead
        allow_buy_no = strategy_config.execution.buy_no and days_ahead == 0
        if not allow_buy_yes and not allow_buy_no:
            continue
        filtered_events.append(event)
    return filtered_events


class TemperatureLiveCycleReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cycle_number: int
    started_at: str
    finished_at: str
    step_count: int
    discovery_mode: str
    configured_city_filter_count: int
    global_top_k_buckets: int
    resolved_city_count: int
    eligible_event_count: int
    rejected_event_count: int
    session_run_id: str | None = None
    city_results: list[TemperatureAutomationCityResult] = Field(default_factory=list)
    reconciliation_healthy: bool | None = None
    reconciliation_actions: list[str] = Field(default_factory=list)
    reconciliation_mismatch_count: int = 0
    screened_buy_yes_count: int = 0
    approved_buy_no_count: int = 0
    submitted_entry_count: int = 0
    filled_entry_count: int = 0
    submitted_exit_count: int = 0
    filled_exit_count: int = 0
    settlement: SettlementReport | None = None
    intent_rows: list[TemperatureIntentLogRow] = Field(default_factory=list)
    catalog_warnings: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _breakout_signal_key(market_event_id: str, signal_type: str) -> str:
    return f"{market_event_id}::{signal_type}"


class TemperatureLiveDaemonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    final_status: str
    stop_reason: str | None = None
    cycle_count: int
    cycles: list[TemperatureLiveCycleReport]
    errors: list[str]
    started_at: str
    finished_at: str
    transition_count: int


class _PersistedLiveMaintenanceState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    last_forecast_cycle_at: datetime | None = None
    cycle_inputs: list[TemperaturePaperCycleInput] = Field(default_factory=list)
    breakout_watch_inputs: list["_PersistedLiveBreakoutWatchInput"] = Field(default_factory=list)
    last_breakout_poll_at: datetime | None = None
    breakout_processed_signal_times: dict[str, datetime] = Field(default_factory=dict)


class _PersistedLiveBreakoutWatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: TemperatureMarketEvent
    city_profile: TemperatureCityProfile


@dataclass(frozen=True, slots=True)
class TemperatureLiveDaemonConfig:
    enabled: bool
    cycle_interval_seconds: int
    cycle_jitter_seconds: int
    failure_backoff_seconds: int
    failure_backoff_max_seconds: int
    max_consecutive_failures: int
    step_count: int
    auto_redeem: bool
    breakout_poll_seconds: int
    align_start_to_hour: bool = True


class EnvDrivenTemperatureLiveCycleRunner:
    def __init__(
        self,
        context: BootstrapContext,
        *,
        stop_requested=None,
        stack: TemperatureLiveStack | None = None,
    ) -> None:
        self._context = context
        self._stop_requested = stop_requested or (lambda: False)
        self._stack = stack or build_temperature_live_stack(context)
        self._ledger = PaperExecutionLedger()
        self._exposure = TemperatureExposureSnapshot()
        self._exposure_builder = TemperatureExposureBuilder()
        self._tracked_events_by_id: dict[str, TemperatureMarketEvent] = {}
        self._maintenance_cycle_inputs: list[TemperaturePaperCycleInput] = []
        self._breakout_watch_inputs: list[_PersistedLiveBreakoutWatchInput] = []
        self._last_breakout_poll_at: datetime | None = None
        self._breakout_processed_signal_times: dict[str, datetime] = {}
        self._last_forecast_cycle_at = None
        self._maintenance_hour_start = None
        self._next_cycle_mode = "global_scan"
        self._orderbook_cache = (
            None
            if getattr(self._stack, "public_client", None) is None
            else LocalOrderBookCache(self._stack.public_client)
        )
        self._next_day_no_anchor_states: dict[str, TemperatureNextDayNoAnchorState] = (
            self._load_next_day_no_anchor_states()
        )
        self._same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] = (
            self._load_same_day_no_anchor_states()
        )
        bootstrap_now = utc_now()
        restored_maintenance_state = self._restore_persisted_maintenance_state(bootstrap_now)
        self._config = TemperatureLiveDaemonConfig(
            enabled=context.env_settings.polymarket_automation_enabled,
            cycle_interval_seconds=_FORECAST_CYCLE_INTERVAL_SECONDS,
            cycle_jitter_seconds=max(context.env_settings.polymarket_automation_cycle_jitter_seconds, 0),
            failure_backoff_seconds=max(context.env_settings.polymarket_automation_failure_backoff_seconds, 0),
            failure_backoff_max_seconds=max(
                context.env_settings.polymarket_automation_failure_backoff_max_seconds,
                0,
            ),
            max_consecutive_failures=max(
                context.env_settings.polymarket_automation_max_consecutive_failures,
                1,
            ),
            step_count=1,
            auto_redeem=context.env_settings.polymarket_automation_auto_redeem_enabled,
            breakout_poll_seconds=max(
                context.env_settings.polymarket_temperature_breakout_poll_seconds,
                30,
            ),
            align_start_to_hour=not _resume_requested() and not restored_maintenance_state,
        )

    def _load_next_day_no_anchor_states(self) -> dict[str, TemperatureNextDayNoAnchorState]:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return {}
        return run_state_store.load_next_day_no_anchor_states()

    def _load_same_day_no_anchor_states(self) -> dict[str, TemperatureSameDayNoAnchorState]:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return {}
        return run_state_store.load_same_day_no_anchor_states()

    def _reset_runtime_state(self) -> None:
        self._ledger = PaperExecutionLedger()
        self._exposure = TemperatureExposureSnapshot()
        self._tracked_events_by_id = {}
        self._maintenance_cycle_inputs = []
        self._breakout_watch_inputs = []
        self._last_breakout_poll_at = None
        self._breakout_processed_signal_times = {}
        self._last_forecast_cycle_at = None
        self._maintenance_hour_start = None
        self._next_cycle_mode = "global_scan"
        self._next_day_no_anchor_states = self._load_next_day_no_anchor_states()
        self._same_day_no_anchor_states = self._load_same_day_no_anchor_states()
        self._restore_persisted_maintenance_state(utc_now())

    def _load_persisted_maintenance_state(self) -> _PersistedLiveMaintenanceState | None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return None
        raw_state = run_state_store.load_live_maintenance_state()
        if not raw_state:
            return None
        try:
            return _PersistedLiveMaintenanceState.model_validate(raw_state)
        except Exception:
            return None

    def _restore_persisted_maintenance_state(self, now: datetime) -> bool:
        persisted_state = self._load_persisted_maintenance_state()
        if (
            persisted_state is None
            or persisted_state.last_forecast_cycle_at is None
            or not persisted_state.cycle_inputs
        ):
            return False
        maintenance_hour_start = _local_forecast_cycle_start(persisted_state.last_forecast_cycle_at)
        if (
            _local_forecast_cycle_start(now) != maintenance_hour_start
            or _is_local_forecast_cycle_boundary(now)
        ):
            return False
        self._last_forecast_cycle_at = persisted_state.last_forecast_cycle_at
        self._maintenance_hour_start = maintenance_hour_start
        self._maintenance_cycle_inputs = _as_maintenance_watch_cycle_inputs(
            persisted_state.cycle_inputs
        )
        self._breakout_watch_inputs = [
            watch_input.model_copy(deep=True)
            for watch_input in persisted_state.breakout_watch_inputs
        ]
        self._last_breakout_poll_at = persisted_state.last_breakout_poll_at
        self._breakout_processed_signal_times = dict(
            persisted_state.breakout_processed_signal_times
        )
        self._tracked_events_by_id = {
            cycle_input.event.market_event_id: cycle_input.event.model_copy(deep=True)
            for cycle_input in self._maintenance_cycle_inputs
        }
        for watch_input in self._breakout_watch_inputs:
            self._tracked_events_by_id.setdefault(
                watch_input.event.market_event_id,
                watch_input.event.model_copy(deep=True),
            )
        self._next_cycle_mode = "t1_maintenance"
        return True

    def recover_from_error(self, error: Exception) -> None:
        del error
        self._reset_runtime_state()

    @property
    def config(self) -> TemperatureLiveDaemonConfig:
        return self._config

    def stop_reason(self) -> str | None:
        if self._stop_requested():
            return "manual_stop"
        if self._kill_switch_active():
            return "kill_switch_active"
        return None

    def next_wait_seconds(self, now=None) -> int:
        reference_time = now or utc_now()
        seconds_until_next_hour = _seconds_until_next_forecast_cycle(reference_time)
        if self._scheduled_discovery_mode(reference_time) != "t1_maintenance":
            if (
                self._last_forecast_cycle_at is not None
                and _local_forecast_cycle_start(reference_time)
                > _local_forecast_cycle_start(self._last_forecast_cycle_at)
            ):
                return 0
            return seconds_until_next_hour

        t1_seconds = self._stack.strategy_config.execution.t1_seconds
        if t1_seconds >= seconds_until_next_hour:
            wait_seconds = seconds_until_next_hour
        elif (
            seconds_until_next_hour - t1_seconds
            <= _TOP_OF_FORECAST_CYCLE_GUARD_SECONDS
        ):
            wait_seconds = seconds_until_next_hour
        else:
            wait_seconds = t1_seconds
        breakout_wait_seconds = self._seconds_until_breakout_poll(reference_time)
        if breakout_wait_seconds is None:
            return wait_seconds
        return min(wait_seconds, breakout_wait_seconds)

    def should_log_next_wait(self, now=None) -> bool:
        reference_time = now or utc_now()
        wait_seconds = self.next_wait_seconds(reference_time)
        if wait_seconds <= 0:
            return True
        return self._should_run_forecast_cycle(reference_time + timedelta(seconds=wait_seconds))

    def planned_discovery_mode(self, now=None) -> str:
        reference_time = now or utc_now()
        return self._scheduled_discovery_mode(reference_time)

    def run_cycle(self, cycle_number: int) -> TemperatureLiveCycleReport:
        self._raise_if_stopping("cycle bootstrap")
        started_at = utc_now()
        if self._scheduled_discovery_mode(started_at) == "global_scan":
            report = self._run_forecast_cycle(cycle_number=cycle_number, started_at=started_at)
        else:
            report = self._run_maintenance_cycle(cycle_number=cycle_number, started_at=started_at)
        if (
            self._last_forecast_cycle_at is not None
            and _local_forecast_cycle_start(utc_now())
            > _local_forecast_cycle_start(self._last_forecast_cycle_at)
        ):
            return report
        if self._breakout_poll_due(started_at):
            self._raise_if_stopping("breakout poll")
            breakout_session_result = self._run_breakout_cycle(
                cycle_number=cycle_number,
                started_at=started_at,
            )
            report = self._merge_breakout_cycle_report(
                report=report,
                session_result=breakout_session_result,
            )
        return report

    def _apply_official_observation_resolutions(
        self,
        *,
        cycle_outputs,
        now: datetime,
    ) -> None:
        resolution_service = getattr(self._stack, "observation_resolution_service", None)
        if resolution_service is None:
            return
        resolution_result = resolution_service.apply(
            ledger=self._ledger,
            cycle_outputs=list(cycle_outputs),
            now=now,
        )
        self._ledger = resolution_result.ledger

    def _run_forecast_cycle(
        self,
        *,
        cycle_number: int,
        started_at,
    ) -> TemperatureLiveCycleReport:
        self._log_balance_snapshot()
        pre_reconciliation = self._stack.live_reconciliation_service.reconcile(
            ledger=self._ledger,
            now=started_at,
        )
        self._ledger = pre_reconciliation.ledger
        pre_cycle_exposure = self._exposure_builder.from_observed_portfolio(
            observed=pre_reconciliation.observed,
            previous=self._exposure,
        )
        if self._tracked_events_by_id:
            pre_cycle_exposure = self._exposure_builder.from_ledger(
                ledger=self._ledger,
                events=list(self._tracked_events_by_id.values()),
                previous=pre_cycle_exposure,
            )
        self._exposure = pre_cycle_exposure
        result = self._stack.automation_service.run_once(
            strategy_config=self._stack.strategy_config,
            now=started_at,
            step_count=self._config.step_count,
            run_id=f"temperature-live-daemon-{cycle_number}",
            export_replay_dataset=False,
            initial_ledger=self._ledger,
            initial_exposure=self._exposure,
            initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
            initial_next_day_no_anchor_states=self._next_day_no_anchor_states,
        )
        reconciliation_healthy = None
        reconciliation_actions: list[str] = []
        reconciliation_mismatch_count = 0
        settlement = None
        current_events = []
        if result.session_result is not None:
            self._ledger = result.session_result.batch_result.ledger.model_copy(deep=True)
            self._exposure = result.session_result.batch_result.exposure.model_copy(deep=True)
            self._next_day_no_anchor_states = {
                market_event_id: state.model_copy(deep=True)
                for market_event_id, state in result.session_result.next_day_no_anchor_states.items()
            }
            self._same_day_no_anchor_states = {
                market_event_id: state.model_copy(deep=True)
                for market_event_id, state in result.session_result.same_day_no_anchor_states.items()
            }
            current_events = [
                output.cycle_input.event
                for output in result.session_result.batch_result.outputs
            ]
            for event in current_events:
                self._tracked_events_by_id[event.market_event_id] = event
            self._apply_official_observation_resolutions(
                cycle_outputs=result.session_result.batch_result.outputs,
                now=started_at,
            )
            self._maintenance_cycle_inputs = self._build_maintenance_watch_inputs(
                automation_result=result,
                started_at=started_at,
            )
            self._breakout_watch_inputs = self._build_breakout_watch_inputs(
                automation_result=result,
                started_at=started_at,
            )
            current_breakout_event_ids = {
                watch_input.event.market_event_id for watch_input in self._breakout_watch_inputs
            }
            self._breakout_processed_signal_times = {
                signal_key: signal_at
                for signal_key, signal_at in self._breakout_processed_signal_times.items()
                if signal_key.rsplit("::", 1)[0] in current_breakout_event_ids
            }
            reconciliation = self._stack.live_reconciliation_service.reconcile(
                ledger=self._ledger,
                now=started_at,
            )
            self._ledger = reconciliation.ledger
            reconciliation_healthy = reconciliation.reconciliation.snapshot.healthy
            reconciliation_actions = list(reconciliation.reconciliation.snapshot.actions)
            reconciliation_mismatch_count = len(
                reconciliation.reconciliation.snapshot.position_size_mismatches
            )
        else:
            self._maintenance_cycle_inputs = []
            self._breakout_watch_inputs = []
            self._breakout_processed_signal_times = {}
        if self._config.auto_redeem:
            self._raise_if_stopping("settlement watcher")
            settlement = self._stack.settlement_service.run_cycle()
            feedback = self._stack.settlement_feedback_service.apply(
                ledger=self._ledger,
                settlement=settlement,
                now=started_at,
            )
            self._ledger = feedback.ledger
        self._exposure = self._exposure_builder.from_ledger(
            ledger=self._ledger,
            events=list(self._tracked_events_by_id.values()),
            previous=self._exposure,
        )
        finished_at = utc_now()
        self._last_forecast_cycle_at = started_at
        self._maintenance_hour_start = (
            _local_forecast_cycle_start(started_at) if self._maintenance_cycle_inputs else None
        )
        self._next_cycle_mode = (
            "t1_maintenance" if self._maintenance_hour_start is not None else "global_scan"
        )
        self._prune_same_day_no_anchor_states(now=finished_at)
        self._prune_next_day_no_anchor_states(now=finished_at)
        self._persist_same_day_no_anchor_states()
        self._persist_next_day_no_anchor_states()
        self._persist_maintenance_state()
        return self._build_cycle_report(
            cycle_number=cycle_number,
            started_at=started_at,
            finished_at=finished_at,
            session_result=result.session_result,
            discovery_mode="global_scan",
            city_results=result.city_results,
            eligible_event_count=result.eligible_event_count,
            rejected_event_count=sum(len(snapshot.rejected_events) for snapshot in result.catalog_snapshots),
            catalog_warnings=_build_catalog_warnings(catalog_snapshots=result.catalog_snapshots),
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            settlement=settlement,
        )

    def _run_maintenance_cycle(
        self,
        *,
        cycle_number: int,
        started_at,
    ) -> TemperatureLiveCycleReport:
        if self._last_forecast_cycle_at is None or not self._maintenance_cycle_inputs:
            raise RuntimeError("maintenance cycle requested before forecast cache is available")
        pre_reconciliation = self._stack.live_reconciliation_service.reconcile(
            ledger=self._ledger,
            now=started_at,
        )
        self._ledger = pre_reconciliation.ledger
        self._exposure = self._exposure_builder.from_observed_portfolio(
            observed=pre_reconciliation.observed,
            previous=self._exposure,
        )
        if self._tracked_events_by_id:
            self._exposure = self._exposure_builder.from_ledger(
                ledger=self._ledger,
                events=list(self._tracked_events_by_id.values()),
                previous=self._exposure,
            )
        maintenance_inputs = _build_maintenance_cycle_inputs(
            self._maintenance_cycle_inputs,
            catalog_service=self._stack.catalog_service,
            now=started_at,
            t1_seconds=self._stack.strategy_config.execution.t1_seconds,
            last_forecast_cycle_at=self._last_forecast_cycle_at,
        )
        maintenance_inputs = self._refresh_maintenance_forecasts(
            cycle_inputs=maintenance_inputs,
            now=started_at,
        )
        maintenance_inputs = self._overlay_live_orderbooks(maintenance_inputs)
        session_result = self._stack.session_service.run_session(
            strategy_config=self._stack.strategy_config,
            cycle_inputs=maintenance_inputs,
            now=started_at,
            run_id=f"temperature-live-daemon-maintenance-{cycle_number}",
            export_replay_dataset=False,
            initial_ledger=self._ledger,
            initial_exposure=self._exposure,
            initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
            initial_next_day_no_anchor_states=self._next_day_no_anchor_states,
        )
        self._ledger = session_result.batch_result.ledger.model_copy(deep=True)
        self._exposure = session_result.batch_result.exposure.model_copy(deep=True)
        self._next_day_no_anchor_states = {
            market_event_id: state.model_copy(deep=True)
            for market_event_id, state in session_result.next_day_no_anchor_states.items()
        }
        self._same_day_no_anchor_states = {
            market_event_id: state.model_copy(deep=True)
            for market_event_id, state in session_result.same_day_no_anchor_states.items()
        }
        for output in session_result.batch_result.outputs:
            self._tracked_events_by_id[output.cycle_input.event.market_event_id] = output.cycle_input.event
        self._apply_official_observation_resolutions(
            cycle_outputs=session_result.batch_result.outputs,
            now=started_at,
        )
        self._maintenance_cycle_inputs = _as_maintenance_watch_cycle_inputs(maintenance_inputs)
        reconciliation = self._stack.live_reconciliation_service.reconcile(
            ledger=self._ledger,
            now=started_at,
        )
        self._ledger = reconciliation.ledger
        reconciliation_healthy = reconciliation.reconciliation.snapshot.healthy
        reconciliation_actions = list(reconciliation.reconciliation.snapshot.actions)
        reconciliation_mismatch_count = len(
            reconciliation.reconciliation.snapshot.position_size_mismatches
        )
        finished_at = utc_now()
        if not self._maintenance_cycle_inputs:
            self._maintenance_hour_start = None
            self._next_cycle_mode = "global_scan"
        elif self._maintenance_hour_start is None:
            self._maintenance_hour_start = _local_forecast_cycle_start(started_at)
            self._next_cycle_mode = "t1_maintenance"
        elif _local_forecast_cycle_start(finished_at) > self._maintenance_hour_start:
            self._maintenance_hour_start = None
            self._next_cycle_mode = "global_scan"
        else:
            self._next_cycle_mode = "t1_maintenance"
        self._prune_same_day_no_anchor_states(now=finished_at)
        self._prune_next_day_no_anchor_states(now=finished_at)
        self._persist_same_day_no_anchor_states()
        self._persist_next_day_no_anchor_states()
        self._persist_maintenance_state()
        return self._build_cycle_report(
            cycle_number=cycle_number,
            started_at=started_at,
            finished_at=finished_at,
            session_result=session_result,
            discovery_mode="t1_maintenance",
            city_results=[],
            eligible_event_count=len(maintenance_inputs),
            rejected_event_count=0,
            catalog_warnings=[],
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            settlement=None,
        )

    def _refresh_maintenance_forecasts(
        self,
        *,
        cycle_inputs: list[TemperaturePaperCycleInput],
        now: datetime,
    ) -> list[TemperaturePaperCycleInput]:
        forecast_cycle_builder = getattr(self._stack, "forecast_cycle_builder", None)
        logger = getattr(self._context, "logger", None)
        refreshed_inputs: list[TemperaturePaperCycleInput] = []
        for cycle_input in cycle_inputs:
            requires_refresh = (
                cycle_input.maintenance_only
                and cycle_input.allow_ordinary_buy_no_entry_during_maintenance
            )
            if not requires_refresh:
                refreshed_inputs.append(cycle_input)
                continue
            if forecast_cycle_builder is None or cycle_input.city_profile is None:
                refreshed_inputs.append(
                    cycle_input.model_copy(
                        update={"allow_ordinary_buy_no_entry_during_maintenance": False}
                    )
                )
                continue
            try:
                refreshed = forecast_cycle_builder.build_cycle_input(
                    event=cycle_input.event,
                    city=cycle_input.city_profile,
                    forecast=self._stack.strategy_config.forecast,
                    now=now,
                    remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                    fee_rate_bps=cycle_input.fee_rate_bps,
                    require_primary_ensemble=False,
                )
            except Exception as exc:
                if logger is not None:
                    logger.warning(
                        "maintenance 预测刷新失败，关闭当轮新入场：%s，原因：%s",
                        cycle_input.event.market_event_id,
                        exc,
                    )
                refreshed_inputs.append(
                    cycle_input.model_copy(
                        update={"allow_ordinary_buy_no_entry_during_maintenance": False}
                    )
                )
                continue
            refreshed_inputs.append(
                cycle_input.model_copy(
                    update={
                        "event": refreshed.event,
                        "distribution": refreshed.distribution,
                        "forecast_snapshot": refreshed.forecast_snapshot,
                        "city_profile": refreshed.city_profile,
                    }
                )
            )
        return refreshed_inputs

    def _build_cycle_report(
        self,
        *,
        cycle_number: int,
        started_at,
        finished_at,
        session_result,
        discovery_mode: str,
        city_results: list[TemperatureAutomationCityResult],
        eligible_event_count: int,
        rejected_event_count: int,
        catalog_warnings: list[str],
        reconciliation_healthy,
        reconciliation_actions,
        reconciliation_mismatch_count: int,
        settlement,
    ) -> TemperatureLiveCycleReport:
        warnings = list(catalog_warnings)
        warnings.extend(
            warning
            for city_result in city_results
            for warning in city_result.warnings
        )
        execution_summary = (
            build_temperature_execution_summary(session_result)
            if session_result is not None
            else TemperatureExecutionSummary()
        )
        if settlement is not None:
            warnings.extend(settlement.warnings)
        return TemperatureLiveCycleReport(
            cycle_number=cycle_number,
            started_at=started_at.isoformat(),
            finished_at=finished_at.isoformat(),
            step_count=self._config.step_count,
            discovery_mode=discovery_mode,
            configured_city_filter_count=len(self._stack.strategy_config.universe.target_cities),
            global_top_k_buckets=self._stack.strategy_config.universe.global_top_k_buckets,
            resolved_city_count=sum(1 for city_result in city_results if city_result.status == "resolved"),
            eligible_event_count=eligible_event_count,
            rejected_event_count=rejected_event_count,
            session_run_id=session_result.run.run_id if session_result is not None else None,
            city_results=city_results,
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            screened_buy_yes_count=execution_summary.screened_buy_yes_count,
            approved_buy_no_count=execution_summary.approved_buy_no_count,
            submitted_entry_count=execution_summary.submitted_entry_count,
            filled_entry_count=execution_summary.filled_entry_count,
            submitted_exit_count=execution_summary.submitted_exit_count,
            filled_exit_count=execution_summary.filled_exit_count,
            settlement=settlement,
            intent_rows=execution_summary.intent_rows,
            catalog_warnings=catalog_warnings,
            warnings=warnings,
        )

    def _build_breakout_watch_inputs(
        self,
        *,
        automation_result,
        started_at: datetime,
    ) -> list[_PersistedLiveBreakoutWatchInput]:
        strategy_config = self._stack.strategy_config
        if not strategy_config.execution.buy_no or (
            not strategy_config.execution.breakout_enabled
            and not strategy_config.execution.pullback_enabled
        ):
            return []
        cities_by_key = {
            city_result.city_profile.city_key: city_result.city_profile
            for city_result in automation_result.city_results
            if city_result.city_profile is not None
        }
        if not cities_by_key:
            return []
        watch_inputs_by_event_id: dict[str, _PersistedLiveBreakoutWatchInput] = {}
        for snapshot in automation_result.catalog_snapshots:
            for event in snapshot.eligible_events:
                if event.city_key not in cities_by_key:
                    continue
                if not self._is_same_day_wunderground_breakout_event(
                    event=event,
                    now=started_at,
                ):
                    continue
                watch_inputs_by_event_id[event.market_event_id] = _PersistedLiveBreakoutWatchInput(
                    event=event.model_copy(deep=True),
                    city_profile=cities_by_key[event.city_key].model_copy(deep=True),
                )
        return [
            watch_inputs_by_event_id[market_event_id]
            for market_event_id in sorted(watch_inputs_by_event_id)
        ]

    def _build_maintenance_watch_inputs(
        self,
        *,
        automation_result,
        started_at: datetime,
    ) -> list[TemperaturePaperCycleInput]:
        session_result = automation_result.session_result
        if session_result is None:
            return []
        fallback_inputs = _as_maintenance_watch_cycle_inputs(
            [output.cycle_input for output in session_result.batch_result.outputs]
        )
        strategy_config = self._stack.strategy_config
        if not strategy_config.execution.buy_no:
            return fallback_inputs
        forecast_cycle_builder = getattr(self._stack, "forecast_cycle_builder", None)
        if forecast_cycle_builder is None or not automation_result.catalog_snapshots:
            return fallback_inputs
        cities_by_key = {
            city_result.city_profile.city_key: city_result.city_profile
            for city_result in automation_result.city_results
            if city_result.city_profile is not None
        }
        if not cities_by_key:
            return fallback_inputs
        events_by_id: dict[str, TemperatureMarketEvent] = {}
        for snapshot in automation_result.catalog_snapshots:
            for event in snapshot.eligible_events:
                if event.city_key not in cities_by_key:
                    continue
                events_by_id[event.market_event_id] = event
        watch_events = _filter_maintenance_watch_events(
            events=list(events_by_id.values()),
            now=started_at,
            strategy_config=strategy_config,
        )
        if not watch_events:
            return fallback_inputs
        try:
            cycle_inputs = forecast_cycle_builder.build_cycle_inputs(
                events=watch_events,
                cities_by_key=cities_by_key,
                forecast=strategy_config.forecast,
                now=started_at,
                require_primary_ensemble=strategy_config.execution.buy_yes,
            )
        except Exception:
            return fallback_inputs
        return _as_maintenance_watch_cycle_inputs(cycle_inputs)

    def _should_run_forecast_cycle(self, now) -> bool:
        return self._scheduled_discovery_mode(now) == "global_scan"

    def _scheduled_discovery_mode(self, now) -> str:
        if _is_local_forecast_cycle_boundary(now):
            return "global_scan"
        if (
            self._next_cycle_mode == "t1_maintenance"
            and self._maintenance_hour_start is not None
            and self._maintenance_cycle_inputs
            and _local_forecast_cycle_start(now) == self._maintenance_hour_start
        ):
            return "t1_maintenance"
        if (
            self._maintenance_hour_start is not None
            and _local_forecast_cycle_start(now) > self._maintenance_hour_start
        ):
            self._maintenance_hour_start = None
            self._next_cycle_mode = "global_scan"
        return "global_scan"

    def _overlay_live_orderbooks(
        self,
        cycle_inputs: list[TemperaturePaperCycleInput],
    ) -> list[TemperaturePaperCycleInput]:
        if self._orderbook_cache is None or not cycle_inputs:
            return cycle_inputs
        token_ids: list[str] = []
        for cycle_input in cycle_inputs:
            for bucket in cycle_input.event.buckets:
                token_ids.append(bucket.primary_yes_token_id)
                if bucket.no_token_id is not None:
                    token_ids.append(bucket.no_token_id)
        try:
            self._orderbook_cache.prefetch(token_ids, refresh=True)
        except Exception:
            return cycle_inputs
        refreshed_inputs: list[TemperaturePaperCycleInput] = []
        for cycle_input in cycle_inputs:
            refreshed_buckets = []
            for bucket in cycle_input.event.buckets:
                updates = {}
                try:
                    yes_book = self._orderbook_cache.get(bucket.primary_yes_token_id)
                    updates["best_bid"] = yes_book.best_bid
                    updates["best_ask"] = yes_book.best_ask
                except Exception:
                    pass
                if bucket.no_token_id is not None:
                    try:
                        no_book = self._orderbook_cache.get(bucket.no_token_id)
                        updates["no_best_bid"] = no_book.best_bid
                        updates["no_best_ask"] = no_book.best_ask
                    except Exception:
                        pass
                refreshed_buckets.append(
                    bucket if not updates else bucket.model_copy(update=updates)
                )
            refreshed_inputs.append(
                cycle_input.model_copy(
                    update={
                        "event": cycle_input.event.model_copy(update={"buckets": refreshed_buckets})
                    }
                )
            )
        return refreshed_inputs

    @staticmethod
    def _is_same_day_wunderground_breakout_event(
        *,
        event: TemperatureMarketEvent,
        now: datetime,
    ) -> bool:
        if str(event.resolution_source.source_name or "").casefold() != "wunderground.com":
            return False
        local_today = now.astimezone(ZoneInfo(event.timezone)).date()
        return event.target_date == local_today

    def _seconds_until_breakout_poll(self, reference_time: datetime) -> int | None:
        if not self._breakout_watch_inputs:
            return None
        if self._last_breakout_poll_at is None:
            return 0
        elapsed_seconds = int((reference_time - self._last_breakout_poll_at).total_seconds())
        return max(self._config.breakout_poll_seconds - max(elapsed_seconds, 0), 0)

    def _breakout_poll_due(self, reference_time: datetime) -> bool:
        breakout_wait_seconds = self._seconds_until_breakout_poll(reference_time)
        return breakout_wait_seconds is not None and breakout_wait_seconds <= 0

    def _run_breakout_cycle(
        self,
        *,
        cycle_number: int,
        started_at: datetime,
    ):
        del cycle_number
        if not self._breakout_watch_inputs:
            self._last_breakout_poll_at = started_at
            self._persist_maintenance_state()
            return None
        forecast_cycle_builder = getattr(self._stack, "forecast_cycle_builder", None)
        session_service = getattr(self._stack, "session_service", None)
        logger = getattr(self._context, "logger", None)
        if forecast_cycle_builder is None or session_service is None:
            self._last_breakout_poll_at = started_at
            self._persist_maintenance_state()
            return None

        breakout_signal_times: dict[str, datetime] = {}
        breakout_cycle_inputs: list[TemperaturePaperCycleInput] = []
        for watch_input in self._breakout_watch_inputs:
            try:
                cycle_input = forecast_cycle_builder.build_cycle_input(
                    event=watch_input.event,
                    city=watch_input.city_profile,
                    forecast=self._stack.strategy_config.forecast,
                    now=started_at,
                    require_primary_ensemble=False,
                )
            except Exception as exc:
                if logger is not None:
                    logger.warning(
                        "breakout 历史轮询构建失败，跳过城市：%s %s，原因：%s",
                        watch_input.event.city_key,
                        watch_input.event.target_date.isoformat(),
                        exc,
                    )
                continue
            observation = cycle_input.forecast_snapshot.official_observation
            signal_types: list[str] = []
            for signal_type, signal_at in self._collect_breakout_signals(
                observation=observation,
                city_key=watch_input.event.city_key,
                timezone_name=watch_input.event.timezone,
                breakout_enabled=self._stack.strategy_config.execution.breakout_enabled,
                pullback_enabled=self._stack.strategy_config.execution.pullback_enabled,
            ).items():
                signal_key = _breakout_signal_key(watch_input.event.market_event_id, signal_type)
                previous_signal_at = self._breakout_processed_signal_times.get(signal_key)
                if previous_signal_at is not None and signal_at <= previous_signal_at:
                    continue
                signal_types.append(signal_type)
                breakout_signal_times[signal_key] = signal_at
            if not signal_types:
                continue
            breakout_cycle_inputs.append(
                cycle_input.model_copy(
                    update={
                        "breakout_only": True,
                        "breakout_signal_types": tuple(signal_types),
                        "skip_inventory_maintenance": True,
                    }
                )
            )

        if not breakout_cycle_inputs:
            self._last_breakout_poll_at = started_at
            self._persist_maintenance_state()
            return None

        breakout_cycle_inputs = self._overlay_live_orderbooks(breakout_cycle_inputs)
        session_result = session_service.run_session(
            strategy_config=self._stack.strategy_config,
            cycle_inputs=breakout_cycle_inputs,
            now=started_at,
            run_id=f"temperature-live-daemon-breakout-{started_at.isoformat()}",
            export_replay_dataset=False,
            initial_ledger=self._ledger,
            initial_exposure=self._exposure,
            initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
            initial_next_day_no_anchor_states=self._next_day_no_anchor_states,
            apply_top_k_selection=False,
        )
        self._ledger = session_result.batch_result.ledger.model_copy(deep=True)
        self._exposure = session_result.batch_result.exposure.model_copy(deep=True)
        self._next_day_no_anchor_states = {
            market_event_id: state.model_copy(deep=True)
            for market_event_id, state in session_result.next_day_no_anchor_states.items()
        }
        self._same_day_no_anchor_states = {
            market_event_id: state.model_copy(deep=True)
            for market_event_id, state in session_result.same_day_no_anchor_states.items()
        }
        for output in session_result.batch_result.outputs:
            self._tracked_events_by_id[output.cycle_input.event.market_event_id] = (
                output.cycle_input.event
            )
        self._apply_official_observation_resolutions(
            cycle_outputs=session_result.batch_result.outputs,
            now=started_at,
        )
        self._breakout_processed_signal_times.update(breakout_signal_times)
        self._last_breakout_poll_at = started_at
        self._persist_same_day_no_anchor_states()
        self._persist_next_day_no_anchor_states()
        self._persist_maintenance_state()
        return session_result

    @staticmethod
    def _collect_breakout_signals(
        observation: OfficialObservationSnapshot | None,
        *,
        city_key: str,
        timezone_name: str,
        breakout_enabled: bool = True,
        pullback_enabled: bool = True,
    ) -> dict[str, datetime]:
        if observation is None or observation.status != "success":
            return {}
        signals: dict[str, datetime] = {}
        if breakout_enabled and observation.new_high_at is not None:
            signals["new_high"] = observation.new_high_at
        if (
            pullback_enabled
            and
            observation.first_pullback_at is not None
            and observation.first_pullback_at.astimezone(ZoneInfo(timezone_name)).time()
            >= _official_pullback_breakout_start_local_time(
                city_key=city_key,
                source_name=observation.source_name,
            )
        ):
            signals["first_pullback"] = observation.first_pullback_at
        return signals

    @staticmethod
    def _merge_breakout_cycle_report(
        *,
        report: TemperatureLiveCycleReport,
        session_result,
    ) -> TemperatureLiveCycleReport:
        if session_result is None:
            return report
        execution_summary = build_temperature_execution_summary(session_result)
        return report.model_copy(
            update={
                "finished_at": utc_now().isoformat(),
                "approved_buy_no_count": (
                    report.approved_buy_no_count + execution_summary.approved_buy_no_count
                ),
                "submitted_entry_count": (
                    report.submitted_entry_count + execution_summary.submitted_entry_count
                ),
                "filled_entry_count": (
                    report.filled_entry_count + execution_summary.filled_entry_count
                ),
                "submitted_exit_count": (
                    report.submitted_exit_count + execution_summary.submitted_exit_count
                ),
                "filled_exit_count": (
                    report.filled_exit_count + execution_summary.filled_exit_count
                ),
                "intent_rows": list(report.intent_rows) + execution_summary.intent_rows,
            }
        )

    def _kill_switch_active(self) -> bool:
        kill_switch_path = self._stack.strategy_config.runtime.kill_switch_file
        return bool(kill_switch_path and kill_switch_path.exists())

    def _raise_if_stopping(self, phase: str) -> None:
        if self._stop_requested():
            raise CycleStopRequestedError(f"cycle stop requested during {phase}")

    def _log_balance_snapshot(self) -> None:
        logger = getattr(self._context, "logger", None)
        if logger is None:
            return
        cash_balance = self._available_balance_usd()
        positions_value = self._positions_value_usd()
        total_assets = self._total_assets_usd(
            cash_balance=cash_balance,
            positions_value=positions_value,
        )
        tradable = self._effective_available_balance_usd(cash_balance)
        logger.info(
            "账户总资产：%s，现金余额：%s，可交易余额：%s，持仓市值：%s",
            _format_balance(total_assets),
            _format_balance(cash_balance),
            _format_balance(tradable),
            _format_balance(positions_value),
        )

    def _available_balance_usd(self) -> Decimal | None:
        trading_client = getattr(self._stack, "trading_client", None)
        if trading_client is None:
            return None
        try:
            payload = trading_client.get_balance_allowance(asset_type="COLLATERAL")
        except Exception:
            return None
        return _extract_collateral_balance(payload)

    def _positions_value_usd(self) -> Decimal | None:
        data_api_client = getattr(self._stack, "data_api_client", None)
        portfolio_service = getattr(self._stack, "portfolio_service", None)
        funder_address = getattr(portfolio_service, "funder_address", None)
        if data_api_client is None or not funder_address:
            return None
        try:
            payload = data_api_client.get_value(user=funder_address)
        except Exception:
            return None
        return _extract_positions_value(payload)

    @staticmethod
    def _total_assets_usd(
        *,
        cash_balance: Decimal | None,
        positions_value: Decimal | None,
    ) -> Decimal | None:
        if cash_balance is None and positions_value is None:
            return None
        return (cash_balance or Decimal("0")) + (positions_value or Decimal("0"))

    def _effective_available_balance_usd(self, balance: Decimal | None) -> Decimal | None:
        if balance is None:
            return None
        runtime_config = getattr(self._context, "runtime_config", None)
        trading_config = getattr(runtime_config, "trading", None)
        use_available_balance = getattr(trading_config, "use_available_balance", True)
        min_cash_buffer_usd = getattr(trading_config, "min_cash_buffer_usd", Decimal("25"))
        if not use_available_balance:
            return balance
        return max(Decimal("0"), balance - Decimal(str(min_cash_buffer_usd)))

    def _prune_next_day_no_anchor_states(self, *, now) -> None:
        retained: dict[str, TemperatureNextDayNoAnchorState] = {}
        for market_event_id, state in self._next_day_no_anchor_states.items():
            local_today = now.astimezone(ZoneInfo(state.timezone)).date()
            if (state.target_date - local_today).days <= 0:
                continue
            retained[market_event_id] = state
        self._next_day_no_anchor_states = retained

    def _prune_same_day_no_anchor_states(self, *, now) -> None:
        retained: dict[str, TemperatureSameDayNoAnchorState] = {}
        for market_event_id, state in self._same_day_no_anchor_states.items():
            local_today = now.astimezone(ZoneInfo(state.timezone)).date()
            if state.target_date < local_today:
                continue
            retained[market_event_id] = state
        self._same_day_no_anchor_states = retained

    def _persist_next_day_no_anchor_states(self) -> None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return
        run_state_store.save_next_day_no_anchor_states(self._next_day_no_anchor_states)

    def _persist_same_day_no_anchor_states(self) -> None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return
        run_state_store.save_same_day_no_anchor_states(self._same_day_no_anchor_states)

    def _persist_maintenance_state(self) -> None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return
        payload = _PersistedLiveMaintenanceState(
            last_forecast_cycle_at=self._last_forecast_cycle_at,
            cycle_inputs=self._maintenance_cycle_inputs,
            breakout_watch_inputs=self._breakout_watch_inputs,
            last_breakout_poll_at=self._last_breakout_poll_at,
            breakout_processed_signal_times=self._breakout_processed_signal_times,
        )
        run_state_store.save_live_maintenance_state(payload.model_dump(mode="json"))


def build_env_temperature_live_daemon(context: BootstrapContext) -> TemperatureLiveDaemonService:
    stop_event = threading.Event()
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stop_requested=stop_event.is_set)
    if not runner.config.enabled:
        raise ConfigurationError("POLYMARKET_AUTOMATION_ENABLED must be true to start the temperature live daemon")
    return TemperatureLiveDaemonService(
        cycle_runner=runner,
        logger=context.logger,
        stop_event=stop_event,
        report_path=(
            Path(context.env_settings.polymarket_automation_report_json)
            if context.env_settings.polymarket_automation_report_json
            else None
        ),
        heartbeat_path=(
            Path(context.env_settings.polymarket_automation_heartbeat_json)
            if context.env_settings.polymarket_automation_heartbeat_json
            else None
        ),
        telegram_notifier=build_env_telegram_notifier(context.env_settings, logger=context.logger),
        report_model=TemperatureLiveDaemonReport,
    )


__all__ = [
    "EnvDrivenTemperatureLiveCycleRunner",
    "TemperatureLiveCycleReport",
    "TemperatureLiveDaemonConfig",
    "TemperatureLiveDaemonReport",
    "TemperatureLiveDaemonService",
    "build_env_temperature_live_daemon",
    "daemon_report_json",
]
