import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event, Thread
from types import SimpleNamespace

import httpx

from pm_path_arb.app.temperature_paper_daemon import (
    EnvDrivenTemperaturePaperCycleRunner,
    TemperaturePaperCycleReport,
    TemperaturePaperDaemonConfig,
    TemperaturePaperDaemonService,
    TemperatureIntentLogRow,
    _format_cycle_summary,
    _format_cycle_intent_telegram_table,
    _format_next_run_time,
    _format_temperature_value,
    _should_print_intent,
    _seconds_until_next_forecast_cycle,
    _seconds_until_next_hour,
    build_temperature_execution_summary,
)
from pm_path_arb.common.errors import CycleStopRequestedError, IllegalStateTransitionError
from pm_path_arb.common.types import Side
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.catalog import CatalogSnapshot, MarketRejectionReason, MarketRejectionRecord
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.temperature.execution import (
    PaperExecutionBatchResult,
    PaperExecutionIntentResult,
    PaperExecutionLedger,
)
from pm_path_arb.temperature.execution.lifecycle import OrderLifecycleUpdate
from pm_path_arb.temperature.models import (
    ExecutionIntent,
    PricingExplanation,
    TemperatureBucketMarket,
    TemperatureOrder,
)
from pm_path_arb.temperature.orchestration import TemperaturePaperAutomationResult
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    TemperatureBucketShape,
    TemperatureOrderState,
    TemperatureRuntimeMode,
)


class _FakeRunner:
    def __init__(self, *, stop_reason: str | None = None) -> None:
        self.config = TemperaturePaperDaemonConfig(
            enabled=True,
            cycle_interval_seconds=0,
            cycle_jitter_seconds=0,
            failure_backoff_seconds=5,
            failure_backoff_max_seconds=30,
            max_consecutive_failures=2,
            step_count=1,
        )
        self._stop_reason = stop_reason

    def stop_reason(self) -> str | None:
        return self._stop_reason

    def next_wait_seconds(self, now: datetime | None = None) -> int:
        return _seconds_until_next_forecast_cycle(now or datetime.now(UTC))

    def should_log_next_wait(self, now: datetime | None = None) -> bool:
        del now
        return True

    def planned_discovery_mode(self, now: datetime | None = None) -> str:
        del now
        return "global_scan"

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        return TemperaturePaperCycleReport(
            cycle_number=cycle_number,
            started_at="2026-04-01T00:00:00+00:00",
            finished_at="2026-04-01T00:00:01+00:00",
            step_count=1,
            discovery_mode="global_scan",
            configured_city_filter_count=1,
            global_top_k_buckets=10,
            resolved_city_count=1,
            eligible_event_count=2,
            rejected_event_count=1,
            session_run_id="temperature-daemon-1",
            intent_rows=[],
            warnings=[],
        )


class _FakeLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def info(self, message: str, *args) -> None:
        self.messages.append(message % args if args else message)

    def warning(self, message: str, *args) -> None:
        self.messages.append(message % args if args else message)

    def error(self, message: str, *args) -> None:
        self.messages.append(message % args if args else message)


class _FakeTelegramNotifier:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def send_cycle_update(self, *, summary: str, table: str | None = None) -> None:
        self.calls.append((summary, table))


class _FailOnceTelegramNotifier(_FakeTelegramNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    def send_cycle_update(self, *, summary: str, table: str | None = None) -> None:
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("telegram unavailable")
        super().send_cycle_update(summary=summary, table=table)


class _IntentRunner(_FakeRunner):
    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        report = super().run_cycle(cycle_number)
        return report.model_copy(
            update={
                "approved_buy_no_count": 2,
                "submitted_entry_count": 1,
                "filled_entry_count": 0,
                "intent_rows": [
                    TemperatureIntentLogRow(
                        market_name="London 2026-04-03",
                        local_time="2026-04-03 09:00",
                        direction="买YES",
                        bucket_label="18°C",
                        price="0.41",
                        shares="10",
                        execution_status="已提交",
                    ),
                    TemperatureIntentLogRow(
                        market_name="Shanghai 2026-04-04",
                        local_time="2026-04-03 15:00",
                        direction="买NO",
                        bucket_label="24°C+",
                        price="0.92",
                        shares="10",
                        execution_status="待对账",
                    ),
                ]
            }
        )


class _MaintenanceRunner(_IntentRunner):
    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        return super().run_cycle(cycle_number).model_copy(
            update={
                "discovery_mode": "t1_maintenance",
                "resolved_city_count": 0,
                "eligible_event_count": 12,
            }
        )


class _BreakoutPollRunner(_IntentRunner):
    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        return super().run_cycle(cycle_number).model_copy(
            update={
                "discovery_mode": "breakout_poll",
                "resolved_city_count": 0,
                "eligible_event_count": 40,
            }
        )


class _MaintenanceThenGlobalRunner(_IntentRunner):
    def __init__(self) -> None:
        super().__init__()
        self._calls = 0

    def stop_reason(self) -> str | None:
        return "test_stop" if self._calls >= 2 else None

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        self._calls += 1
        report = super().run_cycle(cycle_number)
        if self._calls == 1:
            return report.model_copy(
                update={
                    "discovery_mode": "t1_maintenance",
                    "resolved_city_count": 0,
                    "eligible_event_count": 12,
                }
            )
        return report


class _BreakoutThenGlobalRunner(_IntentRunner):
    def __init__(self) -> None:
        super().__init__()
        self._calls = 0

    def stop_reason(self) -> str | None:
        return "test_stop" if self._calls >= 2 else None

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        self._calls += 1
        if self._calls == 1:
            return _BreakoutPollRunner().run_cycle(cycle_number)
        return super().run_cycle(cycle_number)


class _MaintenanceThenTwoGlobalRunner(_IntentRunner):
    def __init__(self) -> None:
        super().__init__()
        self._calls = 0

    def stop_reason(self) -> str | None:
        return "test_stop" if self._calls >= 3 else None

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        self._calls += 1
        report = super().run_cycle(cycle_number)
        if self._calls == 1:
            return report.model_copy(
                update={
                    "discovery_mode": "t1_maintenance",
                    "resolved_city_count": 0,
                    "eligible_event_count": 12,
                }
            )
        return report


class _AlwaysFailRunner(_FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self._calls = 0

    def stop_reason(self) -> str | None:
        if self._calls >= 2:
            return "test_stop"
        return None

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        del cycle_number
        self._calls += 1
        raise httpx.ConnectError("temporary network failure", request=httpx.Request("GET", "https://example.com"))


class _RecoveringIllegalTransitionRunner(_FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self._calls = 0
        self.recovered_errors: list[str] = []

    def stop_reason(self) -> str | None:
        return "test_stop" if self._calls >= 2 else None

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        del cycle_number
        self._calls += 1
        if self._calls == 1:
            raise IllegalStateTransitionError("illegal transition for position_thesis: reducing -> orphaned_needs_reconcile")
        return super().run_cycle(self._calls)

    def recover_from_error(self, error: Exception) -> None:
        self.recovered_errors.append(str(error))


class _FakeStopEvent:
    def __init__(self) -> None:
        self.waits = []
        self._event = Event()

    def is_set(self) -> bool:
        return self._event.is_set()

    def set(self) -> None:
        self._event.set()

    def wait(self, timeout=None) -> bool:
        self.waits.append(timeout)
        return False


class _CooperativeRunner(_FakeRunner):
    def __init__(self, stop_event: Event) -> None:
        super().__init__()
        self._stop_event = stop_event

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        del cycle_number
        while not self._stop_event.is_set():
            time.sleep(0.01)
        raise CycleStopRequestedError("cycle stop requested during test")


class _SilentWaitRunner(_FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self._ran = False

    def stop_reason(self) -> str | None:
        return "test_stop" if self._ran else None

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        self._ran = True
        return super().run_cycle(cycle_number)

    def should_log_next_wait(self, now: datetime | None = None) -> bool:
        del now
        return False


class _FakeAutomationService:
    def __init__(self) -> None:
        self.calls = []

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        return TemperaturePaperAutomationResult(eligible_event_count=3)


class _FakeAutomationServiceWithNonWuRejection:
    def __init__(self) -> None:
        self.calls = []

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        return TemperaturePaperAutomationResult(
            eligible_event_count=0,
            catalog_snapshots=[
                CatalogSnapshot(
                    city_key="london",
                    rejected_events=[
                        MarketRejectionRecord(
                            market_event_id="event-non-wu",
                            city_key="london",
                            reason=MarketRejectionReason.UNSUPPORTED_RESOLUTION_SOURCE,
                            details="only wunderground.com settlement sources are allowed",
                        )
                    ],
                )
            ],
        )


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(t1_seconds=180),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )


def test_temperature_paper_daemon_runs_multiple_cycles_and_stops_at_max_cycles(monkeypatch) -> None:
    monkeypatch.setattr(
        TemperaturePaperDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 0,
    )
    daemon = TemperaturePaperDaemonService(cycle_runner=_FakeRunner())

    report = daemon.run(max_cycles=2)

    assert report.final_status == "STOPPED"
    assert report.stop_reason == "max_cycles_reached"
    assert report.cycle_count == 2


def test_temperature_paper_daemon_does_not_wait_for_next_hour_on_start(monkeypatch) -> None:
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(cycle_runner=_FakeRunner(), stop_event=stop_event)

    monkeypatch.setattr(
        TemperaturePaperDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 0,
    )
    monkeypatch.setattr(
        "pm_path_arb.app.temperature_paper_daemon.utc_now",
        lambda: datetime(2026, 4, 3, 10, 58, 55, tzinfo=UTC),
    )

    report = daemon.run(max_cycles=1)

    assert report.cycle_count == 1
    assert stop_event.waits == []


def test_temperature_paper_daemon_applies_exponential_backoff_for_failures() -> None:
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(cycle_runner=_AlwaysFailRunner(), stop_event=stop_event)

    report = daemon.run()

    assert report.final_status == "STOPPED"
    assert report.stop_reason == "test_stop"
    assert len(report.errors) == 2
    assert stop_event.waits[:2] == [5, 10]


def test_temperature_paper_daemon_recovers_from_illegal_transition_without_exiting(monkeypatch) -> None:
    stop_event = _FakeStopEvent()
    runner = _RecoveringIllegalTransitionRunner()
    daemon = TemperaturePaperDaemonService(cycle_runner=runner, stop_event=stop_event)

    monkeypatch.setattr(
        TemperaturePaperDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 0,
    )

    report = daemon.run()

    assert report.final_status == "STOPPED"
    assert report.stop_reason == "test_stop"
    assert report.cycle_count == 1
    assert len(report.errors) == 1
    assert runner.recovered_errors == [
        "illegal transition for position_thesis: reducing -> orphaned_needs_reconcile"
    ]


def test_temperature_paper_daemon_writes_report_and_heartbeat_files(tmp_path) -> None:
    report_path = tmp_path / "daemon-report.json"
    heartbeat_path = tmp_path / "daemon-heartbeat.json"
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_FakeRunner(),
        report_path=report_path,
        heartbeat_path=heartbeat_path,
    )

    report = daemon.run(max_cycles=1)

    assert report.final_status == "STOPPED"
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
    assert persisted["cycle_count"] == 1
    assert heartbeat["phase"] == "stopped"
    assert heartbeat["last_cycle"]["eligible_event_count"] == 2


def test_temperature_paper_daemon_logs_intent_table() -> None:
    logger = _FakeLogger()
    daemon = TemperaturePaperDaemonService(cycle_runner=_IntentRunner(), logger=logger)

    daemon.run(max_cycles=1)

    intent_log = next(message for message in logger.messages if "过去 10 分钟下单执行结果" in message)
    assert "市场名称" in intent_log
    assert "执行状态" in intent_log
    assert "模型预测概率" not in intent_log
    assert "盘口概率" not in intent_log
    assert "当前结算源温度" in intent_log
    assert "预测温度" in intent_log
    assert "+----------------" in intent_log
    assert "London 2026-04-03" in intent_log
    assert "买YES" in intent_log
    assert "已提交" in intent_log
    assert "Shanghai 2026-04-04" in intent_log
    assert "买NO" in intent_log
    assert "待对账" in intent_log


def test_temperature_paper_daemon_keeps_maintenance_cycles_silent() -> None:
    logger = _FakeLogger()
    telegram = _FakeTelegramNotifier()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_MaintenanceRunner(),
        logger=logger,
        telegram_notifier=telegram,
    )

    daemon.run(max_cycles=1)

    assert logger.messages == []
    assert len(telegram.calls) == 1


def test_temperature_paper_daemon_rolls_unsurfaced_orders_into_next_surface() -> None:
    logger = _FakeLogger()
    telegram = _FakeTelegramNotifier()
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_MaintenanceThenGlobalRunner(),
        logger=logger,
        stop_event=stop_event,
        telegram_notifier=telegram,
    )

    report = daemon.run(max_cycles=2)

    assert report.stop_reason == "max_cycles_reached"
    assert len(telegram.calls) == 1
    summary, table = telegram.calls[0]
    assert "NO 获批 4 条" in summary
    assert "入场提交 2 条/成交 0 条" in summary
    assert table is not None
    assert table.count("London 2026-04-03") == 2
    assert table.count("Shanghai 2026-04-04") == 2


def test_temperature_paper_daemon_retries_failed_telegram_summary_on_next_surface() -> None:
    logger = _FakeLogger()
    telegram = _FailOnceTelegramNotifier()
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_MaintenanceThenTwoGlobalRunner(),
        logger=logger,
        stop_event=stop_event,
        telegram_notifier=telegram,
    )

    report = daemon.run(max_cycles=3)

    assert report.stop_reason == "max_cycles_reached"
    assert telegram.attempts == 2
    assert len(telegram.calls) == 1
    summary, table = telegram.calls[0]
    assert "NO 获批 6 条" in summary
    assert "入场提交 3 条/成交 0 条" in summary
    assert table is not None
    assert table.count("London 2026-04-03") == 3
    assert table.count("Shanghai 2026-04-04") == 3
    assert any("telegram 推送失败" in message for message in logger.messages)


def test_temperature_paper_daemon_flushes_unsurfaced_orders_before_stop() -> None:
    logger = _FakeLogger()
    telegram = _FakeTelegramNotifier()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_MaintenanceRunner(),
        logger=logger,
        telegram_notifier=telegram,
    )

    report = daemon.run(max_cycles=1)

    assert report.stop_reason == "max_cycles_reached"
    assert len(telegram.calls) == 1
    summary, table = telegram.calls[0]
    assert summary.startswith("停止前补发过去 10 分钟下单汇总：")
    assert "NO 获批 2 条" in summary
    assert "入场提交 1 条/成交 0 条" in summary
    assert table is not None
    assert "London 2026-04-03" in table
    assert "Shanghai 2026-04-04" in table


def test_temperature_paper_daemon_formats_telegram_table_in_chinese() -> None:
    cycle = TemperaturePaperCycleReport(
        cycle_number=1,
        started_at="2026-04-01T00:00:00+00:00",
        finished_at="2026-04-01T00:00:01+00:00",
        step_count=1,
        discovery_mode="global_scan",
        configured_city_filter_count=0,
        global_top_k_buckets=10,
        resolved_city_count=1,
        eligible_event_count=1,
        rejected_event_count=0,
        intent_rows=[
            TemperatureIntentLogRow(
                market_name="London 2026-04-03",
                local_time="2026-04-03 09:00",
                direction="买YES",
                bucket_label="18°C",
                price="0.41",
                shares="10",
                execution_status="已成交",
                model_probability="73%",
                market_probability="41%",
                official_temperature="17°C",
                predicted_temperature="",
            )
        ],
    )

    telegram_table = _format_cycle_intent_telegram_table(cycle)

    assert telegram_table is not None
    assert "过去 10 分钟下单执行结果：" in telegram_table
    assert "市场名称" in telegram_table
    assert "当地时间" in telegram_table
    assert "方向" in telegram_table
    assert "执行状态" in telegram_table
    assert "模型预测概率" not in telegram_table
    assert "盘口概率" not in telegram_table
    assert "买YES" in telegram_table
    assert "已成交" in telegram_table


def test_temperature_paper_daemon_formats_temperatures_with_strategy_bucket_rules() -> None:
    assert _format_temperature_value(Decimal("21.667"), "C") == "21°C"
    assert _format_temperature_value(Decimal("17.778"), "C") == "18°C"
    assert _format_temperature_value(Decimal("21.667"), "F") == "71°F"


def test_temperature_paper_daemon_summary_uses_approved_and_real_execution_counts() -> None:
    cycle = TemperaturePaperCycleReport(
        cycle_number=3,
        started_at="2026-04-01T00:00:00+00:00",
        finished_at="2026-04-01T00:00:01+00:00",
        step_count=1,
        discovery_mode="global_scan",
        configured_city_filter_count=0,
        global_top_k_buckets=10,
        resolved_city_count=2,
        eligible_event_count=4,
        rejected_event_count=1,
        screened_buy_yes_count=3,
        approved_buy_no_count=2,
        submitted_entry_count=1,
        filled_entry_count=1,
        submitted_exit_count=2,
        filled_exit_count=1,
        top_yes_summaries=["London 18C ev=0.050"],
    )

    summary = _format_cycle_summary(cycle)

    assert "YES 筛选 3 条" in summary
    assert "NO 获批 2 条" in summary
    assert "入场提交 1 条/成交 1 条" in summary
    assert "离场提交 2 条/成交 1 条" in summary


def test_temperature_paper_daemon_summary_can_override_visible_cycle_number() -> None:
    cycle = TemperaturePaperCycleReport(
        cycle_number=10,
        started_at="2026-04-01T00:00:00+00:00",
        finished_at="2026-04-01T00:00:01+00:00",
        step_count=1,
        discovery_mode="global_scan",
        configured_city_filter_count=0,
        global_top_k_buckets=10,
        resolved_city_count=2,
        eligible_event_count=4,
        rejected_event_count=1,
        warnings=[],
    )

    summary = _format_cycle_summary(cycle, display_cycle_number=1)

    assert summary.startswith("第 1 轮完成：")


def test_temperature_paper_daemon_summary_surfaces_catalog_warning_excerpt() -> None:
    cycle = TemperaturePaperCycleReport(
        cycle_number=1,
        started_at="2026-04-01T00:00:00+00:00",
        finished_at="2026-04-01T00:00:01+00:00",
        step_count=1,
        discovery_mode="global_scan",
        configured_city_filter_count=0,
        global_top_k_buckets=10,
        resolved_city_count=1,
        eligible_event_count=2,
        rejected_event_count=1,
        catalog_warnings=["已拉黑 1 个非 WU 结算源市场：当前仅允许 wunderground.com 结算源"],
    )

    summary = _format_cycle_summary(cycle)

    assert "已拉黑 1 个非 WU 结算源市场" in summary


def test_temperature_paper_daemon_builds_execution_summary_from_execution_results_only() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-18",
        token_id="token-18",
        condition_id="cond-18",
        raw_label="18C",
        bucket_label="18C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("18"),
        upper_bound_c=Decimal("18"),
        best_bid=Decimal("0.20"),
        best_ask=Decimal("0.24"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )
    fair_value = SimpleNamespace(bucket_probability=Decimal("0.70"))
    event = SimpleNamespace(
        display_name="London",
        target_date=datetime(2026, 4, 3, tzinfo=UTC).date(),
        timezone="Europe/London",
    )
    approved_buy_yes = SimpleNamespace(
        envelope=SimpleNamespace(
            candidate=SimpleNamespace(candidate_id="cand-yes", side="buy_yes", ev_net=Decimal("0.09")),
            event=event,
            bucket=bucket,
            fair_value=fair_value,
        )
    )
    approved_buy_no = SimpleNamespace(
        envelope=SimpleNamespace(
            candidate=SimpleNamespace(
                candidate_id="cand-no",
                side="buy_no",
                ev_net=Decimal("0.05"),
                market_price=Decimal("0.21"),
            ),
            event=event,
            bucket=bucket,
            fair_value=fair_value,
        )
    )
    entry_intent = ExecutionIntent(
        intent_id="cand-no:create",
        action=ExecutionIntentAction.CREATE,
        token_id="token-18",
        side=Side.BUY,
        candidate_id="cand-no",
        price=Decimal("0.79"),
        size=Decimal("5"),
        reason="risk_approved_entry",
        created_at=now,
    )
    order = TemperatureOrder(
        order_id="cand-no:create",
        token_id="token-18",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        candidate_id="cand-no",
        price=Decimal("0.79"),
        original_size=Decimal("5"),
        open_size=Decimal("5"),
        created_at=now,
        updated_at=now,
    )
    transitions = [
        OrderLifecycleUpdate(
            order=order,
            transitions=[
                StateTransitionRecord(
                    entity_type="temperature_order",
                    entity_id="cand-no:create",
                    from_state="submitting",
                    to_state="resting",
                    trigger="acknowledge_resting",
                    ts_utc=now,
                )
            ],
        )
    ]
    output_with_execution = SimpleNamespace(
        cycle_result=SimpleNamespace(risk_batch=SimpleNamespace(approved=[approved_buy_yes, approved_buy_no])),
        execution_result=PaperExecutionBatchResult(
            ledger=PaperExecutionLedger(),
            intent_results=[
                PaperExecutionIntentResult(
                    intent=entry_intent,
                    order=order,
                    order_transitions=transitions,
                    filled=False,
                )
            ],
        ),
        cycle_input=SimpleNamespace(
            forecast_snapshot=SimpleNamespace(official_observation=None, official_forecast=None),
            distribution=SimpleNamespace(probabilities_by_temp_c={18: Decimal("1")}),
        ),
    )
    output_without_execution = SimpleNamespace(
        cycle_result=SimpleNamespace(risk_batch=SimpleNamespace(approved=[approved_buy_no])),
        execution_result=None,
        cycle_input=SimpleNamespace(
            forecast_snapshot=SimpleNamespace(official_observation=None, official_forecast=None),
            distribution=SimpleNamespace(probabilities_by_temp_c={18: Decimal("1")}),
        ),
    )
    session_result = SimpleNamespace(
        batch_result=SimpleNamespace(outputs=[output_with_execution, output_without_execution])
    )

    summary = build_temperature_execution_summary(session_result)

    assert summary.screened_buy_yes_count == 1
    assert summary.approved_buy_no_count == 2
    assert summary.submitted_entry_count == 1
    assert summary.filled_entry_count == 0
    assert summary.submitted_exit_count == 0
    assert len(summary.intent_rows) == 1
    assert summary.intent_rows[0].market_name == "London 2026-04-03"
    assert summary.intent_rows[0].execution_status == "已提交"


def test_temperature_paper_daemon_only_prints_intents_at_or_above_55_percent() -> None:
    assert _should_print_intent(probability=Decimal("0.55")) is True
    assert _should_print_intent(probability=Decimal("0.80")) is True
    assert _should_print_intent(probability=Decimal("0.549")) is False


def test_temperature_paper_daemon_execution_status_includes_failure_reason() -> None:
    now = datetime(2026, 4, 3, 10, 0, tzinfo=UTC)
    bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-18",
        token_id="token-18",
        condition_id="condition-18",
        raw_label="18C",
        bucket_label="18C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("18"),
        upper_bound_c=Decimal("18"),
        best_bid=Decimal("0.20"),
        best_ask=Decimal("0.21"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
        active=True,
    )
    fair_value = SimpleNamespace(bucket_probability=Decimal("0.70"))
    event = SimpleNamespace(
        display_name="London",
        target_date=datetime(2026, 4, 3, tzinfo=UTC).date(),
        timezone="Europe/London",
    )
    candidate = SimpleNamespace(
        candidate_id="cand-no",
        side="buy_no",
        entry_price_target=Decimal("0.79"),
        size_target=Decimal("5"),
        ev_net=Decimal("0.12"),
        market_price=Decimal("0.21"),
        reason="risk_approved_entry",
        edge_source="same_day_no_band",
    )
    approved = SimpleNamespace(
        envelope=SimpleNamespace(candidate=candidate, event=event, bucket=bucket, fair_value=fair_value)
    )
    entry_intent = ExecutionIntent(
        intent_id="cand-no:create",
        action=ExecutionIntentAction.CREATE,
        token_id="token-18",
        side=Side.BUY,
        candidate_id="cand-no",
        price=Decimal("0.79"),
        size=Decimal("5"),
        reason="risk_approved_entry",
        created_at=now,
    )
    order = TemperatureOrder(
        order_id="cand-no:create",
        token_id="token-18",
        side=Side.BUY,
        status=TemperatureOrderState.ERROR_PENDING_RECONCILE,
        candidate_id="cand-no",
        price=Decimal("0.79"),
        original_size=Decimal("5"),
        open_size=Decimal("5"),
        created_at=now,
        updated_at=now,
    )
    transitions = [
        OrderLifecycleUpdate(
            order=order,
            transitions=[
                StateTransitionRecord(
                    entity_type="temperature_order",
                    entity_id="cand-no:create",
                    from_state="submitting",
                    to_state="error_pending_reconcile",
                    trigger="submission_ambiguous",
                    reason="PolyApiException[status_code=None, error_message={'error': 'nonce too low'}]",
                    ts_utc=now,
                )
            ],
        )
    ]
    session_result = SimpleNamespace(
        batch_result=SimpleNamespace(
            outputs=[
                SimpleNamespace(
                    cycle_result=SimpleNamespace(risk_batch=SimpleNamespace(approved=[approved])),
                    execution_result=PaperExecutionBatchResult(
                        ledger=PaperExecutionLedger(),
                        intent_results=[
                            PaperExecutionIntentResult(
                                intent=entry_intent,
                                order=order,
                                order_transitions=transitions,
                                filled=False,
                            )
                        ],
                    ),
                    cycle_input=SimpleNamespace(
                        forecast_snapshot=SimpleNamespace(official_observation=None, official_forecast=None),
                        distribution=SimpleNamespace(probabilities_by_temp_c={18: Decimal("1")}),
                    ),
                )
            ]
        )
    )

    summary = build_temperature_execution_summary(session_result)

    assert summary.intent_rows[0].execution_status == (
        "待对账（交易接口异常：PolyApiException[status_code=None, error_message={'error': 'nonce too low'}]）"
    )


def test_temperature_paper_daemon_official_temperature_uses_observed_high_for_all_sides() -> None:
    now = datetime(2026, 4, 3, 10, 0, tzinfo=UTC)
    bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-18",
        token_id="token-18",
        condition_id="condition-18",
        raw_label="18C",
        bucket_label="18C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("18"),
        upper_bound_c=Decimal("18"),
        best_bid=Decimal("0.20"),
        best_ask=Decimal("0.21"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
        active=True,
    )
    fair_value = SimpleNamespace(bucket_probability=Decimal("0.70"))
    event = SimpleNamespace(
        display_name="London",
        target_date=datetime(2026, 4, 3, tzinfo=UTC).date(),
        timezone="Europe/London",
    )
    candidate = SimpleNamespace(
        candidate_id="cand-no",
        side="buy_no",
        entry_price_target=Decimal("0.79"),
        size_target=Decimal("5"),
        ev_net=Decimal("0.12"),
        market_price=Decimal("0.21"),
        reason="risk_approved_entry",
    )
    approved = SimpleNamespace(
        envelope=SimpleNamespace(candidate=candidate, event=event, bucket=bucket, fair_value=fair_value)
    )
    entry_intent = ExecutionIntent(
        intent_id="cand-no:create",
        action=ExecutionIntentAction.CREATE,
        token_id="token-18",
        side=Side.BUY,
        candidate_id="cand-no",
        price=Decimal("0.79"),
        size=Decimal("5"),
        reason="risk_approved_entry",
        created_at=now,
    )
    order = TemperatureOrder(
        order_id="cand-no:create",
        token_id="token-18",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        candidate_id="cand-no",
        price=Decimal("0.79"),
        original_size=Decimal("5"),
        open_size=Decimal("5"),
        created_at=now,
        updated_at=now,
    )
    transitions = [
        OrderLifecycleUpdate(
            order=order,
            transitions=[
                StateTransitionRecord(
                    entity_type="temperature_order",
                    entity_id="cand-no:create",
                    from_state="submitting",
                    to_state="resting",
                    trigger="acknowledge_resting",
                    ts_utc=now,
                )
            ],
        )
    ]
    session_result = SimpleNamespace(
        batch_result=SimpleNamespace(
            outputs=[
                SimpleNamespace(
                    cycle_result=SimpleNamespace(risk_batch=SimpleNamespace(approved=[approved])),
                    execution_result=PaperExecutionBatchResult(
                        ledger=PaperExecutionLedger(),
                        intent_results=[
                            PaperExecutionIntentResult(
                                intent=entry_intent,
                                order=order,
                                order_transitions=transitions,
                                filled=False,
                            )
                        ],
                    ),
                    cycle_input=SimpleNamespace(
                        forecast_snapshot=SimpleNamespace(
                            official_observation=SimpleNamespace(
                                observed_high_c=Decimal("22"),
                                latest_observed_temp_c=Decimal("21"),
                            ),
                            official_forecast=None,
                        ),
                        distribution=SimpleNamespace(probabilities_by_temp_c={18: Decimal("1")}),
                    ),
                )
            ]
        )
    )

    summary = build_temperature_execution_summary(session_result)

    assert len(summary.intent_rows) == 1
    assert summary.intent_rows[0].official_temperature == "22°C"


def test_temperature_paper_daemon_logs_next_run_time(monkeypatch) -> None:
    logger = _FakeLogger()
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(cycle_runner=_FakeRunner(), logger=logger, stop_event=stop_event)

    monkeypatch.setattr(
        TemperaturePaperDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 65,
    )
    monkeypatch.setattr(
        "pm_path_arb.app.temperature_paper_daemon.utc_now",
        lambda: datetime(2026, 4, 3, 10, 58, 55, tzinfo=UTC),
    )

    daemon.run(max_cycles=2)

    assert any("下次运行时间 19:00:00" in message for message in logger.messages)
    assert stop_event.waits[:1] == [65]


def test_temperature_paper_daemon_numbers_surface_messages_by_global_scan_only() -> None:
    logger = _FakeLogger()
    telegram = _FakeTelegramNotifier()
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_MaintenanceThenGlobalRunner(),
        logger=logger,
        stop_event=stop_event,
        telegram_notifier=telegram,
    )

    report = daemon.run(max_cycles=2)

    assert report.stop_reason == "max_cycles_reached"
    assert len(telegram.calls) == 1
    assert telegram.calls[0][0].startswith("第 1 轮完成：")
    assert any("第 1 轮完成：" in message for message in logger.messages)


def test_temperature_paper_daemon_suppresses_breakout_poll_telegram_noise() -> None:
    logger = _FakeLogger()
    telegram = _FakeTelegramNotifier()
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_BreakoutThenGlobalRunner(),
        logger=logger,
        stop_event=stop_event,
        telegram_notifier=telegram,
    )

    report = daemon.run(max_cycles=2)

    assert report.stop_reason == "max_cycles_reached"
    assert len(telegram.calls) == 1
    assert telegram.calls[0][0].startswith("第 1 轮完成：")
    assert all("解析城市 0 个，可交易事件 40 个" not in summary for summary, _ in telegram.calls)
    assert all("解析城市 0 个，可交易事件 40 个" not in message for message in logger.messages)


def test_temperature_paper_daemon_suppresses_next_run_log_for_background_maintenance(monkeypatch) -> None:
    logger = _FakeLogger()
    stop_event = _FakeStopEvent()
    daemon = TemperaturePaperDaemonService(
        cycle_runner=_SilentWaitRunner(),
        logger=logger,
        stop_event=stop_event,
    )

    monkeypatch.setattr(
        TemperaturePaperDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 65,
    )
    monkeypatch.setattr(
        "pm_path_arb.app.temperature_paper_daemon.utc_now",
        lambda: datetime(2026, 4, 3, 10, 58, 55, tzinfo=UTC),
    )

    report = daemon.run()

    assert report.stop_reason == "test_stop"
    assert all("下次运行时间" not in message for message in logger.messages)
    assert stop_event.waits[:1] == [65]


def test_temperature_paper_daemon_can_stop_mid_cycle_without_force_kill() -> None:
    stop_event = Event()
    daemon = TemperaturePaperDaemonService(cycle_runner=_CooperativeRunner(stop_event), stop_event=stop_event)
    result = {}

    def _run() -> None:
        result["report"] = daemon.run()

    thread = Thread(target=_run)
    thread.start()
    time.sleep(0.05)
    daemon.request_stop("signal:2")
    thread.join(timeout=2)

    assert thread.is_alive() is False
    assert result["report"].stop_reason == "signal:2"


def test_env_driven_temperature_paper_cycle_runner_uses_ten_minute_interval() -> None:
    automation_service = _FakeAutomationService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperaturePaperCycleRunner(context, stack=stack)
    report = runner.run_cycle(1)

    assert runner.config.cycle_interval_seconds == 600
    assert report.step_count == 1
    assert report.eligible_event_count == 3
    assert automation_service.calls[0]["step_count"] == 1


def test_env_driven_temperature_paper_cycle_runner_surfaces_non_wu_rejection_warning() -> None:
    automation_service = _FakeAutomationServiceWithNonWuRejection()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperaturePaperCycleRunner(context, stack=stack)
    report = runner.run_cycle(1)

    assert report.rejected_event_count == 1
    assert report.catalog_warnings == [
        "已拉黑 1 个非 WU 结算源市场：当前仅允许 wunderground.com 结算源"
    ]
    assert report.warnings == report.catalog_warnings


def test_env_driven_temperature_paper_cycle_runner_uses_t1_wait_after_forecast_cache() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperaturePaperCycleRunner(context, stack=stack)
    now = datetime(2026, 4, 3, 10, 15, 30, tzinfo=UTC)
    runner._last_forecast_cycle_at = now
    runner._maintenance_cycle_inputs = [object()]

    assert runner.next_wait_seconds(now) == 180


def test_env_driven_temperature_paper_cycle_runner_runs_maintenance_between_forecast_cycles(monkeypatch) -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperaturePaperCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 3, 10, 0, 0, tzinfo=UTC)
    runner._maintenance_cycle_inputs = [object()]
    expected = TemperaturePaperCycleReport(
        cycle_number=2,
        started_at="2026-04-03T10:03:00+00:00",
        finished_at="2026-04-03T10:03:01+00:00",
        step_count=1,
        discovery_mode="t1_maintenance",
        configured_city_filter_count=1,
        global_top_k_buckets=10,
        resolved_city_count=0,
        eligible_event_count=1,
        rejected_event_count=0,
        warnings=[],
    )
    seen = {}

    def _run_maintenance_cycle(*, cycle_number: int, started_at: datetime) -> TemperaturePaperCycleReport:
        seen["cycle_number"] = cycle_number
        seen["started_at"] = started_at
        return expected

    monkeypatch.setattr(runner, "_run_maintenance_cycle", _run_maintenance_cycle)
    monkeypatch.setattr(
        "pm_path_arb.app.temperature_paper_daemon.utc_now",
        lambda: datetime(2026, 4, 3, 10, 3, 0, tzinfo=UTC),
    )

    report = runner.run_cycle(2)

    assert report.discovery_mode == "t1_maintenance"
    assert seen["cycle_number"] == 2


def test_temperature_paper_daemon_waits_until_next_hour(monkeypatch) -> None:
    daemon = TemperaturePaperDaemonService(cycle_runner=_FakeRunner())
    fixed_now = datetime(2026, 4, 3, 10, 15, 30, tzinfo=UTC)

    monkeypatch.setattr("pm_path_arb.app.temperature_paper_daemon.utc_now", lambda: fixed_now)

    assert _seconds_until_next_forecast_cycle(fixed_now) == 270
    assert daemon._next_wait_seconds() == 270
    assert _format_next_run_time(wait_seconds=270, now=fixed_now) == "18:20:00"


def test_temperature_paper_daemon_waits_past_subsecond_top_of_hour_boundary() -> None:
    fixed_now = datetime(2026, 4, 3, 10, 59, 59, 100000, tzinfo=UTC)

    assert _seconds_until_next_forecast_cycle(fixed_now) == 1


def test_env_driven_temperature_paper_cycle_runner_runs_global_scan_immediately_after_crossing_cycle_boundary() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperaturePaperCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 3, 10, 0, 0, tzinfo=UTC)
    runner._maintenance_cycle_inputs = [object()]

    assert runner.next_wait_seconds(datetime(2026, 4, 3, 10, 10, 5, tzinfo=UTC)) == 0
