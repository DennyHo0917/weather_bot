from __future__ import annotations

"""Legacy weather daemon implementation.

The new temperature rewrite will introduce its own runtime path. This daemon
continues to serve only the old weather strategy during migration.
"""

import json
import random
import threading
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.live_runtime import LiveRuntimeController
from pm_path_arb.app.legacy_weather_stack import build_live_polymarket_stack
from pm_path_arb.common.errors import ConfigurationError, CycleStopRequestedError, IllegalStateTransitionError
from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import SystemRunState
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioReconciliationReport
from pm_path_arb.domain.entities.settlement import SettlementReport
from pm_path_arb.weather.models import WeatherCycleReport


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


class LiveCycleReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cycle_number: int
    mode: str
    started_at: str
    finished_at: str
    available_balance_usd: str | None = None
    effective_available_balance_usd: str | None = None
    weather: WeatherCycleReport
    portfolio_reconciliation: LivePortfolioReconciliationReport | None = None
    settlement: SettlementReport | None = None
    warnings: list[str] = []


class LiveDaemonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    final_status: str
    stop_reason: str | None = None
    cycle_count: int
    cycles: list[LiveCycleReport]
    errors: list[str]
    started_at: str
    finished_at: str
    transition_count: int


@dataclass(frozen=True, slots=True)
class LiveDaemonConfig:
    enabled: bool
    mode: str
    cycle_interval_seconds: int
    cycle_jitter_seconds: int
    failure_backoff_seconds: int
    failure_backoff_max_seconds: int
    max_consecutive_failures: int
    auto_redeem: bool
    portfolio_limit: int
    portfolio_offset: int


class LiveCycleRunner(Protocol):
    @property
    def config(self) -> LiveDaemonConfig: ...

    def stop_reason(self) -> str | None: ...

    def run_cycle(self, cycle_number: int) -> LiveCycleReport: ...


class EnvDrivenLiveCycleRunner:
    def __init__(self, context: BootstrapContext, *, stop_requested=None) -> None:
        if context.wallet_context is None:
            raise ConfigurationError("wallet context is required for live daemon")
        self._context = context
        self._stop_requested = stop_requested or (lambda: False)
        self._stack = build_live_polymarket_stack(context)
        self._config = LiveDaemonConfig(
            enabled=context.env_settings.polymarket_automation_enabled,
            mode=context.env_settings.polymarket_automation_mode.strip().lower(),
            cycle_interval_seconds=max(context.runtime_config.trading.daemon_poll_interval_seconds, 1),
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
            auto_redeem=context.env_settings.polymarket_automation_auto_redeem_enabled,
            portfolio_limit=max(1, context.runtime_config.trading.portfolio_limit),
            portfolio_offset=max(0, context.runtime_config.trading.portfolio_offset),
        )
        if self._config.mode not in {"read_only", "dry_run", "live_execute"}:
            raise ConfigurationError(
                "POLYMARKET_AUTOMATION_MODE must be one of read_only, dry_run, live_execute"
            )

    @property
    def config(self) -> LiveDaemonConfig:
        return self._config

    def stop_reason(self) -> str | None:
        if self._stop_requested():
            return "manual_stop"
        if self._kill_switch_active():
            return "kill_switch_active"
        return None

    def run_cycle(self, cycle_number: int) -> LiveCycleReport:
        self._raise_if_stopping("cycle bootstrap")
        started_at = utc_now()
        weather_report = self._stack.weather_service.run_cycle(mode=self._config.mode)
        settlement = None
        if self._config.auto_redeem and self._stack.weather_service.settlement_due(now=started_at):
            self._raise_if_stopping("settlement watcher")
            settlement = self._stack.settlement_service.run_cycle()
            self._stack.weather_service.mark_settlement_check(now=started_at)
        self._raise_if_stopping("portfolio reconcile")
        portfolio_reconciliation = self._stack.portfolio_service.reconcile(
            include_activity=True,
            limit=min(self._config.portfolio_limit, 100),
            offset=self._config.portfolio_offset,
        )
        finished_at = utc_now()
        return LiveCycleReport(
            cycle_number=cycle_number,
            mode=self._config.mode,
            started_at=started_at.isoformat(),
            finished_at=finished_at.isoformat(),
            available_balance_usd=(
                str(weather_report.available_balance_usd)
                if weather_report.available_balance_usd is not None
                else None
            ),
            effective_available_balance_usd=(
                str(weather_report.effective_available_balance_usd)
                if weather_report.effective_available_balance_usd is not None
                else None
            ),
            weather=weather_report,
            portfolio_reconciliation=portfolio_reconciliation,
            settlement=settlement,
            warnings=list(weather_report.warnings),
        )

    def _kill_switch_active(self) -> bool:
        if self._context.env_settings.polymarket_live_kill_switch:
            return True
        kill_switch_path = self._context.env_settings.polymarket_live_kill_switch_path
        return bool(kill_switch_path and kill_switch_path.exists())

    def _raise_if_stopping(self, phase: str) -> None:
        if self._stop_requested():
            raise CycleStopRequestedError(f"cycle stop requested during {phase}")


class LiveDaemonService:
    def __init__(
        self,
        *,
        cycle_runner: LiveCycleRunner,
        runtime_controller: LiveRuntimeController | None = None,
        logger=None,
        stop_event: threading.Event | None = None,
        random_source: random.Random | None = None,
        report_path: Path | None = None,
        heartbeat_path: Path | None = None,
    ) -> None:
        self._cycle_runner = cycle_runner
        self._runtime_controller = runtime_controller or LiveRuntimeController()
        self._logger = logger
        self._stop_event = stop_event or threading.Event()
        self._random = random_source or random.Random()
        self._stop_reason: str | None = None
        self._report_path = report_path
        self._heartbeat_path = heartbeat_path

    def request_stop(self, reason: str = "manual_stop") -> None:
        self._stop_reason = reason
        self._stop_event.set()

    def run(self, *, max_cycles: int | None = None) -> LiveDaemonReport:
        started_at = utc_now()
        system_run, transition_records = self._runtime_controller.start()
        cycles: list[LiveCycleReport] = []
        errors: list[str] = []
        consecutive_failures = 0
        override_wait_seconds: int | None = None

        while not self._stop_event.is_set():
            if max_cycles is not None and len(cycles) >= max_cycles:
                self.request_stop("max_cycles_reached")
                break

            external_stop_reason = self._cycle_runner.stop_reason()
            if external_stop_reason is not None:
                self.request_stop(external_stop_reason)
                break

            self._write_heartbeat(
                run_id=str(system_run.run_id),
                status=system_run.status.value,
                cycles=cycles,
                errors=errors,
                phase="cycle_started",
                active_cycle_number=len(cycles) + 1,
            )
            try:
                cycle_report = self._cycle_runner.run_cycle(len(cycles) + 1)
                cycles.append(cycle_report)
                consecutive_failures = 0
                override_wait_seconds = None
                if self._logger is not None:
                    self._logger.info(
                        "weather daemon cycle completed",
                        extra={
                            "cycle_number": cycle_report.cycle_number,
                            "mode": cycle_report.mode,
                            "discovered_market_count": cycle_report.weather.discovered_market_count,
                            "created_order_count": cycle_report.weather.created_order_count,
                        },
                    )
                if system_run.status in {SystemRunState.DEGRADED, SystemRunState.PAUSED}:
                    system_run, recovered = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.READY,
                        trigger="cycle_recovered",
                    )
                    transition_records.extend(recovered)
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="cycle_completed",
                )
                if max_cycles is not None and len(cycles) >= max_cycles:
                    self.request_stop("max_cycles_reached")
                    break
            except IllegalStateTransitionError as exc:
                system_run, emergency_records = self._runtime_controller.handle_illegal_transition(
                    system_run,
                    exc,
                    trigger="illegal_transition",
                    payload={"source": "live_daemon"},
                )
                transition_records.extend(emergency_records)
                errors.append(f"{type(exc).__name__}: {exc}")
                self._stop_reason = "illegal_transition"
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="illegal_transition",
                    active_cycle_number=len(cycles) + 1,
                )
                break
            except CycleStopRequestedError:
                if self._stop_reason is None:
                    self._stop_reason = "manual_stop"
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="cycle_interrupted",
                    active_cycle_number=len(cycles) + 1,
                )
                break
            except Exception as exc:  # pragma: no cover
                errors.append(f"{type(exc).__name__}: {exc}")
                consecutive_failures += 1
                override_wait_seconds = self._retry_wait_seconds_for(exc, consecutive_failures)
                if self._logger is not None:
                    self._logger.exception("weather daemon cycle failed")
                if system_run.status == SystemRunState.READY:
                    system_run, degraded = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.DEGRADED,
                        trigger="cycle_failed",
                        reason=type(exc).__name__,
                        payload={"error": str(exc)},
                    )
                    transition_records.extend(degraded)
                if (
                    consecutive_failures >= self._cycle_runner.config.max_consecutive_failures
                    and system_run.status in {SystemRunState.READY, SystemRunState.DEGRADED}
                ):
                    system_run, paused = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.PAUSED,
                        trigger="consecutive_failures_exceeded",
                        reason=type(exc).__name__,
                        payload={
                            "error": str(exc),
                            "consecutive_failures": consecutive_failures,
                        },
                    )
                    transition_records.extend(paused)
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="cycle_failed",
                    active_cycle_number=len(cycles) + 1,
                )

            wait_seconds = self._next_wait_seconds(backoff_override_seconds=override_wait_seconds)
            if wait_seconds > 0 and self._stop_event.wait(wait_seconds):
                if self._stop_reason is None:
                    self._stop_reason = "manual_stop"
                break

        system_run, stop_records = self._runtime_controller.graceful_stop(
            system_run,
            trigger=self._stop_reason or "daemon_stop",
        )
        transition_records.extend(stop_records)
        finished_at = utc_now()
        report = LiveDaemonReport(
            run_id=str(system_run.run_id),
            final_status=system_run.status.value,
            stop_reason=self._stop_reason,
            cycle_count=len(cycles),
            cycles=cycles,
            errors=errors,
            started_at=started_at.isoformat(),
            finished_at=finished_at.isoformat(),
            transition_count=len(transition_records),
        )
        if self._report_path is not None:
            _write_json(self._report_path, report.model_dump(mode="json"))
        self._write_heartbeat(
            run_id=report.run_id,
            status=report.final_status,
            cycles=cycles,
            errors=errors,
            final=True,
            stop_reason=report.stop_reason,
            phase="stopped",
        )
        return report

    def _write_heartbeat(
        self,
        *,
        run_id: str,
        status: str,
        cycles: list[LiveCycleReport],
        errors: list[str],
        final: bool = False,
        stop_reason: str | None = None,
        phase: str | None = None,
        active_cycle_number: int | None = None,
    ) -> None:
        if self._heartbeat_path is None:
            return
        last_cycle = cycles[-1].model_dump(mode="json") if cycles else None
        _write_json(
            self._heartbeat_path,
            {
                "run_id": run_id,
                "status": status,
                "stop_reason": stop_reason,
                "cycle_count": len(cycles),
                "error_count": len(errors),
                "errors": errors[-10:],
                "last_cycle": last_cycle,
                "final": final,
                "phase": phase,
                "active_cycle_number": active_cycle_number,
                "updated_at": utc_now().isoformat(),
            },
        )

    def _next_wait_seconds(self, *, backoff_override_seconds: int | None = None) -> int:
        if backoff_override_seconds is not None:
            return max(backoff_override_seconds, 0)
        interval = max(self._cycle_runner.config.cycle_interval_seconds, 0)
        jitter_max = max(self._cycle_runner.config.cycle_jitter_seconds, 0)
        if jitter_max <= 0:
            return interval
        return interval + self._random.randint(0, jitter_max)

    def _retry_wait_seconds_for(self, exc: Exception, consecutive_failures: int) -> int:
        base = max(self._cycle_runner.config.failure_backoff_seconds, 0)
        maximum = max(self._cycle_runner.config.failure_backoff_max_seconds, base)
        retry_after = self._retry_after_seconds(exc)
        if retry_after is not None:
            return min(max(retry_after, base), maximum)
        if base <= 0:
            return 0
        exponent = max(consecutive_failures - 1, 0)
        return min(base * (2**exponent), maximum)

    @staticmethod
    def _retry_after_seconds(exc: Exception) -> int | None:
        if not isinstance(exc, httpx.HTTPStatusError):
            return None
        header = exc.response.headers.get("Retry-After")
        if header is None:
            return None
        value = header.strip()
        if not value:
            return None
        if value.isdigit():
            return max(int(value), 0)
        try:
            target = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        return max(int((target - utc_now()).total_seconds()), 0)


def build_env_live_daemon(context: BootstrapContext) -> LiveDaemonService:
    stop_event = threading.Event()
    runner = EnvDrivenLiveCycleRunner(context, stop_requested=stop_event.is_set)
    if not runner.config.enabled:
        raise ConfigurationError("POLYMARKET_AUTOMATION_ENABLED must be true to start the live daemon")
    return LiveDaemonService(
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
    )


def daemon_report_json(report: LiveDaemonReport) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, default=str)
