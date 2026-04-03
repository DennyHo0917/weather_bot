from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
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
    _HOURLY_CYCLE_INTERVAL_SECONDS,
    TemperatureIntentLogRow,
    build_temperature_intent_rows,
    daemon_report_json,
)
from pm_path_arb.common.errors import CycleStopRequestedError
from pm_path_arb.common.time import utc_now
from pm_path_arb.domain.entities.settlement import SettlementReport
from pm_path_arb.infra.notify import build_env_telegram_notifier
from pm_path_arb.infra.polymarket.parsing import parse_decimal
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import TemperatureMarketEvent, TemperatureNextDayNoAnchorState
from pm_path_arb.temperature.orchestration import TemperatureAutomationCityResult
from pm_path_arb.temperature.risk import TemperatureExposureBuilder, TemperatureExposureSnapshot

_USDC_SCALE = Decimal("1000000")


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
    settlement: SettlementReport | None = None
    intent_rows: list[TemperatureIntentLogRow] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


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
        run_state_store = getattr(self._stack, "run_state_store", None)
        self._next_day_no_anchor_states: dict[str, TemperatureNextDayNoAnchorState] = (
            {}
            if run_state_store is None
            else run_state_store.load_next_day_no_anchor_states()
        )
        self._config = TemperatureLiveDaemonConfig(
            enabled=context.env_settings.polymarket_automation_enabled,
            cycle_interval_seconds=_HOURLY_CYCLE_INTERVAL_SECONDS,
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
            align_start_to_hour=True,
        )

    @property
    def config(self) -> TemperatureLiveDaemonConfig:
        return self._config

    def stop_reason(self) -> str | None:
        if self._stop_requested():
            return "manual_stop"
        if self._kill_switch_active():
            return "kill_switch_active"
        return None

    def run_cycle(self, cycle_number: int) -> TemperatureLiveCycleReport:
        self._raise_if_stopping("cycle bootstrap")
        started_at = utc_now()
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
            current_events = [
                output.cycle_input.event
                for output in result.session_result.batch_result.outputs
            ]
            for event in current_events:
                self._tracked_events_by_id[event.market_event_id] = event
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
        self._prune_next_day_no_anchor_states(now=finished_at)
        self._persist_next_day_no_anchor_states()
        warnings = [
            warning
            for city_result in result.city_results
            for warning in city_result.warnings
        ]
        intent_rows = (
            build_temperature_intent_rows(result.session_result)
            if result.session_result is not None
            else []
        )
        if settlement is not None:
            warnings.extend(settlement.warnings)
        return TemperatureLiveCycleReport(
            cycle_number=cycle_number,
            started_at=started_at.isoformat(),
            finished_at=finished_at.isoformat(),
            step_count=self._config.step_count,
            discovery_mode="global_scan",
            configured_city_filter_count=len(self._stack.strategy_config.universe.target_cities),
            global_top_k_buckets=self._stack.strategy_config.universe.global_top_k_buckets,
            resolved_city_count=sum(1 for city_result in result.city_results if city_result.status == "resolved"),
            eligible_event_count=result.eligible_event_count,
            rejected_event_count=sum(len(snapshot.rejected_events) for snapshot in result.catalog_snapshots),
            session_run_id=result.run.run_id if result.run is not None else None,
            city_results=result.city_results,
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            settlement=settlement,
            intent_rows=intent_rows,
            warnings=warnings,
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
        balance = self._available_balance_usd()
        tradable = self._effective_available_balance_usd(balance)
        logger.info(
            "账户余额：%s，可交易余额：%s",
            _format_balance(balance),
            _format_balance(tradable),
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

    def _persist_next_day_no_anchor_states(self) -> None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return
        run_state_store.save_next_day_no_anchor_states(self._next_day_no_anchor_states)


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
