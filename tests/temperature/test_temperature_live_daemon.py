from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType, Side
from pm_path_arb.app.temperature_live_daemon import (
    EnvDrivenTemperatureLiveCycleRunner,
    TemperatureLiveCycleReport,
    TemperatureLiveDaemonService,
    TemperatureLiveDaemonReport,
)
from pm_path_arb.app.temperature_paper_daemon import TemperaturePaperCycleReport
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.domain.entities.settlement import RedemptionTask, SettlementReport
from pm_path_arb.temperature.catalog import CatalogSnapshot, MarketRejectionReason, MarketRejectionRecord
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    OfficialObservationSnapshot,
    ObservedOpenOrder,
    ObservedPortfolioState,
    PortfolioReconciliationSnapshot,
    PositionThesis,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureCityProfile,
    TemperatureMarketEvent,
    TemperatureNextDayNoAnchorState,
    TemperatureSameDayNoAnchorState,
    TemperatureOrder,
    TemperatureRun,
)
from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.temperature.orchestration import (
    TemperatureAutomationCityResult,
    TemperaturePaperAutomationResult,
    TemperaturePaperBatchResult,
    TemperaturePaperCycleInput,
    TemperaturePaperSessionResult,
)
from pm_path_arb.temperature.persistence import FileTemperatureRunStateStore
from pm_path_arb.temperature.portfolio import TemperatureSettlementFeedbackService
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot
from pm_path_arb.temperature.types import (
    PositionState,
    ResolutionState,
    TemperatureBucketShape,
    TemperatureMarketState,
    TemperatureMetric,
    TemperatureOrderState,
    TemperatureRuntimeMode,
)


class _FakeLiveRunner:
    def __init__(self, *, stop_reason: str | None = None) -> None:
        self.config = SimpleNamespace(
            enabled=True,
            cycle_interval_seconds=0,
            cycle_jitter_seconds=0,
            failure_backoff_seconds=5,
            failure_backoff_max_seconds=30,
            max_consecutive_failures=2,
            step_count=1,
            align_start_to_hour=True,
        )
        self._stop_reason = stop_reason

    def stop_reason(self) -> str | None:
        return self._stop_reason

    def next_wait_seconds(self, now: datetime | None = None) -> int:
        del now
        return 0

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
            eligible_event_count=1,
            rejected_event_count=0,
            session_run_id="temperature-live-daemon-1",
            warnings=[],
        )


class _FakeStructuredLiveRunner(_FakeLiveRunner):
    def run_cycle(self, cycle_number: int) -> TemperatureLiveCycleReport:
        return TemperatureLiveCycleReport(
            cycle_number=cycle_number,
            started_at="2026-04-01T00:00:00+00:00",
            finished_at="2026-04-01T00:00:01+00:00",
            step_count=1,
            discovery_mode="global_scan",
            configured_city_filter_count=1,
            global_top_k_buckets=10,
            resolved_city_count=1,
            eligible_event_count=1,
            rejected_event_count=0,
            session_run_id="temperature-live-daemon-1",
            warnings=[],
        )


class _FakeStopEvent:
    def __init__(self) -> None:
        self.waits = []
        self._is_set = False

    def is_set(self) -> bool:
        return self._is_set

    def set(self) -> None:
        self._is_set = True

    def wait(self, timeout=None) -> bool:
        self.waits.append(timeout)
        return False


class _FakeLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def info(self, message: str, *args) -> None:
        if args:
            message = message % args
        self.messages.append(message)


class _FakeTradingClient:
    def __init__(self, payload) -> None:
        self._payload = payload

    def get_balance_allowance(self, *, asset_type: str):
        assert asset_type == "COLLATERAL"
        return self._payload


class _FakeDataApiClient:
    def __init__(self, payload) -> None:
        self._payload = payload

    def get_value(self, *, user: str):
        assert user == "0xportfolio"
        return self._payload


class _FakePortfolioService:
    def __init__(self, funder_address: str = "0xportfolio") -> None:
        self.funder_address = funder_address


class _FakeAutomationService:
    def __init__(self) -> None:
        self.calls = []

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        now = kwargs["now"]
        order_id = f"exchange-{len(self.calls)}"
        return TemperaturePaperAutomationResult(
            eligible_event_count=2,
            session_result=TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=["london"],
                    started_at=now,
                    updated_at=now,
                ),
                batch_result=TemperaturePaperBatchResult(
                    ledger=PaperExecutionLedger(
                        open_orders={
                            order_id: TemperatureOrder(
                                order_id=order_id,
                                token_id="token-1",
                                side=Side.BUY,
                                status=TemperatureOrderState.RESTING,
                                candidate_id="cand-1",
                                price=Decimal("0.21"),
                                original_size=Decimal("5"),
                                open_size=Decimal("5"),
                                created_at=now,
                                updated_at=now,
                            )
                        },
                        positions={
                            "token-1": PositionThesis(
                                position_id="pos:token-1",
                                token_id="token-1",
                                status=PositionState.OPEN,
                                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                                entry_fair_value=Decimal("0.40"),
                                latest_fair_value=Decimal("0.41"),
                                entry_distribution_id="dist-1",
                                latest_distribution_id="dist-1",
                                entry_price=Decimal("0.21"),
                                current_price=Decimal("0.23"),
                                open_size=Decimal("5"),
                                created_at=now,
                                updated_at=now,
                            )
                        },
                    ),
                    exposure=TemperatureExposureSnapshot(),
                ),
            ),
        )


class _FakeAutomationServiceWithNonWuRejection(_FakeAutomationService):
    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        result = super().run_once(**kwargs)
        return result.model_copy(
            update={
                "catalog_snapshots": [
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
                ]
            }
        )


class _FakeLiveReconciliationService:
    def __init__(self, *, observed: ObservedPortfolioState | None = None, ledger_override=None) -> None:
        self.calls = []
        self._observed = observed or ObservedPortfolioState(generated_at=datetime(2026, 4, 1, 0, 0, tzinfo=UTC))
        self._ledger_override = ledger_override

    def reconcile(self, *, ledger, now, tracked_token_ids=None):
        self.calls.append(
            {
                "ledger": ledger,
                "now": now,
                "tracked_token_ids": tracked_token_ids,
            }
        )
        return SimpleNamespace(
            reconciliation=SimpleNamespace(
                snapshot=PortfolioReconciliationSnapshot(
                    snapshot_id=f"recon-{len(self.calls)}",
                    healthy=True,
                    created_at=now,
                )
            ),
            observed=self._observed.model_copy(update={"generated_at": now}),
            ledger=self._ledger_override if self._ledger_override is not None else ledger,
        )


class _FakeSettlementService:
    def __init__(self) -> None:
        self.calls = 0

    def run_cycle(self) -> SettlementReport:
        self.calls += 1
        now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
        return SettlementReport(
            created_at=now,
            relayer_available=True,
            candidate_count=1,
            submitted_count=1,
            confirmed_count=0,
            succeeded_count=0,
            retryable_count=0,
            skipped_duplicate_count=0,
            failed_count=0,
            canceled_open_order_count=0,
            warnings=["settlement_warning"],
            tasks=[],
        )


class _FakeAutomationServiceWithNextDayAnchor:
    def __init__(self) -> None:
        self.calls = []

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        now = kwargs["now"]
        state = TemperatureNextDayNoAnchorState(
            market_event_id="event-1",
            city_key="london",
            timezone="Europe/London",
            target_date=datetime(2026, 12, 31, tzinfo=UTC).date(),
            reference_unit="C",
            anchor_predicted_bucket=16,
            anchored_at=now,
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            forecast_id=f"official-{len(self.calls)}",
            last_seen_predicted_bucket=16,
            last_seen_at=now,
        )
        return TemperaturePaperAutomationResult(
            eligible_event_count=0,
            session_result=TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=["london"],
                    started_at=now,
                    updated_at=now,
                ),
                batch_result=TemperaturePaperBatchResult(
                    ledger=PaperExecutionLedger(),
                    exposure=TemperatureExposureSnapshot(),
                ),
                next_day_no_anchor_states={"event-1": state},
            ),
        )


class _FakeAutomationServiceWithSameDayAnchor:
    def __init__(self) -> None:
        self.calls = []

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        now = kwargs["now"]
        state = TemperatureSameDayNoAnchorState(
            market_event_id="event-1",
            city_key="seoul",
            timezone="Asia/Seoul",
            target_date=now.astimezone(UTC).date(),
            reference_unit="C",
            protected_predicted_buckets=(18, 19),
            anchored_at=now,
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/kr/seoul/RKSS",
            forecast_id=f"official-{len(self.calls)}",
            last_seen_predicted_bucket=18,
            last_seen_at=now,
        )
        return TemperaturePaperAutomationResult(
            eligible_event_count=0,
            session_result=TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=["seoul"],
                    started_at=now,
                    updated_at=now,
                ),
                batch_result=TemperaturePaperBatchResult(
                    ledger=PaperExecutionLedger(),
                    exposure=TemperatureExposureSnapshot(),
                ),
                same_day_no_anchor_states={"event-1": state},
            ),
        )


class _FakeRedeemSettlementService(_FakeSettlementService):
    def run_cycle(self) -> SettlementReport:
        self.calls += 1
        now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
        return SettlementReport(
            created_at=now,
            relayer_available=True,
            candidate_count=1,
            submitted_count=0,
            confirmed_count=0,
            succeeded_count=1,
            retryable_count=0,
            skipped_duplicate_count=0,
            failed_count=0,
            canceled_open_order_count=0,
            warnings=[],
            tasks=[
                RedemptionTask(
                    task_key="redeem:token-1",
                    action_type=SettlementActionType.REDEEM,
                    funder_address="0xabc",
                    condition_id="cond-1",
                    asset="token-1",
                    size_tokens=Decimal("5"),
                    amount_raw=5_000_000,
                    index_sets=[1],
                    status=RedemptionTaskStatus.SUCCEEDED,
                    created_at=now,
                    updated_at=now,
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
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.LIVE),
    )


def _maintenance_cycle_input(now: datetime) -> TemperaturePaperCycleInput:
    event = TemperatureMarketEvent(
        market_event_id="london:evt-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 4),
        event_id="evt-1",
        event_slug="evt-1",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="token-1",
                yes_token_id="token-1",
                no_token_id="token-1-no",
                condition_id="condition-1",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    return TemperaturePaperCycleInput(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-1",
            city_key="london",
            target_date=event.target_date,
            probabilities_by_temp_c={21: Decimal("1")},
            support_min_c=21,
            support_max_c=21,
            generated_at=now,
        ),
        forecast_snapshot=ForecastSnapshot(
            forecast_snapshot_id="forecast-1",
            city_key="london",
            target_date=event.target_date,
            providers=[],
            built_at=now,
            freshness_ok=True,
            provider_disagreement_score=Decimal("0"),
        ),
    )


def _city_profile() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="london",
        requested_name="London",
        display_name="London",
        timezone="Europe/London",
        latitude=51.5072,
        longitude=-0.1276,
        country_code="GB",
        country="United Kingdom",
        admin1="England",
    )


def _maintenance_watch_event(now: datetime, market_event_id: str) -> TemperatureMarketEvent:
    return _maintenance_cycle_input(now).event.model_copy(
        update={
            "market_event_id": market_event_id,
            "event_id": f"evt-{market_event_id}",
            "event_slug": market_event_id,
        }
    )


class _FakeForecastCycleBuilder:
    def __init__(self) -> None:
        self.calls = []

    def build_cycle_inputs(self, **kwargs) -> list[TemperaturePaperCycleInput]:
        self.calls.append(kwargs)
        now = kwargs["now"]
        cycle_inputs: list[TemperaturePaperCycleInput] = []
        for event in kwargs["events"]:
            cycle_inputs.append(
                TemperaturePaperCycleInput(
                    event=event,
                    distribution=TemperatureDistribution(
                        distribution_id=f"dist-{event.market_event_id}",
                        city_key=event.city_key,
                        target_date=event.target_date,
                        probabilities_by_temp_c={21: Decimal("1")},
                        support_min_c=21,
                        support_max_c=21,
                        generated_at=now,
                    ),
                    forecast_snapshot=ForecastSnapshot(
                        forecast_snapshot_id=f"forecast-{event.market_event_id}",
                        city_key=event.city_key,
                        target_date=event.target_date,
                        providers=[],
                        built_at=now,
                        freshness_ok=True,
                        provider_disagreement_score=Decimal("0"),
                    ),
                )
            )
        return cycle_inputs


class _FakeBreakoutForecastCycleBuilder:
    def __init__(self, *, observation_by_event_id: dict[str, OfficialObservationSnapshot | None]) -> None:
        self.calls = []
        self._observation_by_event_id = observation_by_event_id

    def build_cycle_input(self, **kwargs) -> TemperaturePaperCycleInput:
        self.calls.append(kwargs)
        event = kwargs["event"]
        city = kwargs["city"]
        now = kwargs["now"]
        observation = self._observation_by_event_id.get(event.market_event_id)
        return TemperaturePaperCycleInput(
            event=event,
            distribution=TemperatureDistribution(
                distribution_id=f"dist-{event.market_event_id}",
                city_key=event.city_key,
                target_date=event.target_date,
                probabilities_by_temp_c={21: Decimal("1")},
                support_min_c=21,
                support_max_c=21,
                generated_at=now,
            ),
            forecast_snapshot=ForecastSnapshot(
                forecast_snapshot_id=f"forecast-{event.market_event_id}",
                city_key=event.city_key,
                target_date=event.target_date,
                providers=[],
                official_observation=observation,
                built_at=now,
                freshness_ok=True,
                provider_disagreement_score=Decimal("0"),
            ),
            city_profile=city,
        )


class _FailingMaintenanceForecastCycleBuilder:
    def __init__(self) -> None:
        self.calls = []

    def build_cycle_input(self, **kwargs) -> TemperaturePaperCycleInput:
        self.calls.append(kwargs)
        raise RuntimeError("forecast_unavailable")


class _FakeAutomationServiceWithMaintenanceWatch:
    def __init__(self, events: list[TemperatureMarketEvent]) -> None:
        self.calls = []
        self._events = events

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        now = kwargs["now"]
        city_profile = _city_profile()
        return TemperaturePaperAutomationResult(
            city_results=[
                TemperatureAutomationCityResult(
                    requested_name=city_profile.requested_name or city_profile.display_name,
                    status="resolved",
                    city_profile=city_profile,
                )
            ],
            catalog_snapshots=[
                CatalogSnapshot(
                    city_key=city_profile.city_key,
                    eligible_events=self._events,
                )
            ],
            eligible_event_count=len(self._events),
            session_result=TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=[city_profile.city_key],
                    started_at=now,
                    updated_at=now,
                ),
                batch_result=TemperaturePaperBatchResult(
                    outputs=[],
                    ledger=PaperExecutionLedger(),
                    exposure=TemperatureExposureSnapshot(),
                ),
            ),
        )


class _FakeCatalogService:
    def refresh_event(self, event: TemperatureMarketEvent) -> TemperatureMarketEvent:
        return event


class _FakeMaintenanceSessionService:
    def __init__(self) -> None:
        self.calls = []

    def run_session(self, **kwargs) -> TemperaturePaperSessionResult:
        self.calls.append(kwargs)
        now = kwargs["now"]
        initial_ledger = kwargs["initial_ledger"]
        initial_exposure = kwargs["initial_exposure"]
        return TemperaturePaperSessionResult(
            run=TemperatureRun(
                run_id=kwargs["run_id"],
                mode=TemperatureRuntimeMode.LIVE,
                started_at=now,
                updated_at=now,
            ),
            batch_result=TemperaturePaperBatchResult(
                outputs=[],
                ledger=initial_ledger.model_copy(deep=True),
                exposure=initial_exposure.model_copy(deep=True),
            ),
        )


def test_temperature_live_daemon_runs_multiple_cycles_and_stops_at_max_cycles(monkeypatch) -> None:
    monkeypatch.setattr(
        TemperatureLiveDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 0,
    )
    monkeypatch.setattr(
        TemperatureLiveDaemonService,
        "_initial_start_wait_seconds",
        lambda self: 0,
    )
    daemon = TemperatureLiveDaemonService(cycle_runner=_FakeLiveRunner())

    report = daemon.run(max_cycles=2)

    assert report.final_status == "STOPPED"
    assert report.stop_reason == "max_cycles_reached"
    assert report.cycle_count == 2


def test_temperature_live_daemon_supports_live_report_model(monkeypatch) -> None:
    monkeypatch.setattr(
        TemperatureLiveDaemonService,
        "_next_wait_seconds",
        lambda self, *, backoff_override_seconds=None: 0,
    )
    monkeypatch.setattr(
        TemperatureLiveDaemonService,
        "_initial_start_wait_seconds",
        lambda self: 0,
    )
    daemon = TemperatureLiveDaemonService(
        cycle_runner=_FakeStructuredLiveRunner(),
        report_model=TemperatureLiveDaemonReport,
    )

    report = daemon.run(max_cycles=1)

    assert isinstance(report, TemperatureLiveDaemonReport)
    assert report.final_status == "STOPPED"
    assert report.cycle_count == 1


def test_temperature_live_daemon_waits_for_next_hour_on_start(monkeypatch) -> None:
    from pm_path_arb.app.temperature_paper_daemon import TemperaturePaperDaemonService

    stop_event = _FakeStopEvent()
    daemon = TemperatureLiveDaemonService(cycle_runner=_FakeLiveRunner(), stop_event=stop_event)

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
    assert stop_event.waits[:1] == [65]


def test_env_driven_temperature_live_cycle_runner_uses_ten_minute_interval() -> None:
    automation_service = _FakeAutomationService()
    reconciliation_service = _FakeLiveReconciliationService()
    settlement_service = _FakeSettlementService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=reconciliation_service,
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    report = runner.run_cycle(1)

    assert runner.config.cycle_interval_seconds == 600
    assert report.step_count == 1
    assert report.eligible_event_count == 2
    assert report.reconciliation_healthy is True
    assert report.settlement is not None
    assert settlement_service.calls == 1
    assert "settlement_warning" in report.warnings
    assert automation_service.calls[0]["step_count"] == 1
    assert automation_service.calls[0]["export_replay_dataset"] is False


def test_env_driven_temperature_live_cycle_runner_surfaces_non_wu_rejection_warning() -> None:
    automation_service = _FakeAutomationServiceWithNonWuRejection()
    reconciliation_service = _FakeLiveReconciliationService()
    settlement_service = _FakeSettlementService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=reconciliation_service,
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    report = runner.run_cycle(1)

    assert report.rejected_event_count == 1
    assert report.catalog_warnings == [
        "已拉黑 1 个非 WU 结算源市场：当前仅允许 wunderground.com 结算源"
    ]
    assert "已拉黑 1 个非 WU 结算源市场：当前仅允许 wunderground.com 结算源" in report.warnings


def test_env_driven_temperature_live_cycle_runner_disables_startup_alignment_on_resume(
    monkeypatch,
) -> None:
    automation_service = _FakeAutomationService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    monkeypatch.setenv("TEMPERATURE_LIVE_DAEMON_RESUME", "1")
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)

    assert runner.config.align_start_to_hour is False


def test_env_driven_temperature_live_cycle_runner_restores_same_cycle_window_maintenance_state(
    tmp_path,
    monkeypatch,
) -> None:
    now = datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC)
    last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    cycle_input = _maintenance_cycle_input(last_forecast_cycle_at)
    run_state_store = FileTemperatureRunStateStore(tmp_path / "state")
    run_state_store.save_live_maintenance_state(
        {
            "last_forecast_cycle_at": last_forecast_cycle_at.isoformat(),
            "cycle_inputs": [cycle_input.model_dump(mode="json")],
        }
    )
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
        run_state_store=run_state_store,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    monkeypatch.setattr("pm_path_arb.app.temperature_live_daemon.utc_now", lambda: now)
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)

    assert runner.config.align_start_to_hour is False
    assert runner.planned_discovery_mode(now) == "t1_maintenance"
    assert runner._last_forecast_cycle_at == last_forecast_cycle_at
    assert list(runner._tracked_events_by_id) == [cycle_input.event.market_event_id]


def test_env_driven_temperature_live_cycle_runner_prefers_global_scan_on_exact_cycle_boundary(
    tmp_path,
    monkeypatch,
) -> None:
    now = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    cycle_input = _maintenance_cycle_input(last_forecast_cycle_at)
    run_state_store = FileTemperatureRunStateStore(tmp_path / "state")
    run_state_store.save_live_maintenance_state(
        {
            "last_forecast_cycle_at": last_forecast_cycle_at.isoformat(),
            "cycle_inputs": [cycle_input.model_dump(mode="json")],
        }
    )
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
        run_state_store=run_state_store,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    monkeypatch.setattr("pm_path_arb.app.temperature_live_daemon.utc_now", lambda: now)
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)

    assert runner.planned_discovery_mode(now) == "global_scan"


def test_env_driven_temperature_live_cycle_runner_logs_account_balances() -> None:
    automation_service = _FakeAutomationService()
    reconciliation_service = _FakeLiveReconciliationService()
    settlement_service = _FakeSettlementService()
    logger = _FakeLogger()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=reconciliation_service,
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
        trading_client=_FakeTradingClient(
            {
                "balance": "84960976",
                "allowances": {"default": "0"},
            }
        ),
        data_api_client=_FakeDataApiClient([{"value": "15.5"}]),
        portfolio_service=_FakePortfolioService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
        logger=logger,
        runtime_config=SimpleNamespace(
            trading=SimpleNamespace(
                use_available_balance=True,
                min_cash_buffer_usd=Decimal("25"),
            )
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner.run_cycle(1)

    assert "账户总资产：100.460976，现金余额：84.960976，可交易余额：59.960976，持仓市值：15.5" in logger.messages


def test_env_driven_temperature_live_cycle_runner_carries_forward_ledger_between_cycles() -> None:
    automation_service = _FakeAutomationService()
    settlement_service = _FakeSettlementService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner.run_cycle(1)
    runner.run_cycle(2)

    assert automation_service.calls[0]["initial_ledger"].open_orders == {}
    assert "exchange-1" in automation_service.calls[1]["initial_ledger"].open_orders
    assert settlement_service.calls == 2


def test_env_driven_temperature_live_cycle_runner_builds_watchlist_from_all_filtered_events() -> None:
    now = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    events = [
        _maintenance_watch_event(now, "london:evt-1"),
        _maintenance_watch_event(now, "london:evt-2"),
    ]
    forecast_cycle_builder = _FakeForecastCycleBuilder()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithMaintenanceWatch(events),
        forecast_cycle_builder=forecast_cycle_builder,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert len(forecast_cycle_builder.calls) == 1
    assert [event.market_event_id for event in forecast_cycle_builder.calls[0]["events"]] == [
        "london:evt-1",
        "london:evt-2",
    ]
    assert len(runner._maintenance_cycle_inputs) == 2
    assert all(cycle_input.maintenance_only for cycle_input in runner._maintenance_cycle_inputs)
    assert all(
        cycle_input.allow_ordinary_buy_no_entry_during_maintenance
        for cycle_input in runner._maintenance_cycle_inputs
    )


def test_env_driven_temperature_live_cycle_runner_blocks_next_day_watch_events_until_event_local_midnight() -> None:
    now = datetime(2026, 4, 3, 23, 0, 0, tzinfo=UTC)
    same_day_event = _maintenance_watch_event(now, "london:evt-same-day")
    next_day_event = same_day_event.model_copy(
        update={
            "market_event_id": "london:evt-next-day",
            "event_id": "evt-london:evt-next-day",
            "event_slug": "london:evt-next-day",
            "target_date": date(2026, 4, 5),
        }
    )
    forecast_cycle_builder = _FakeForecastCycleBuilder()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithMaintenanceWatch(
            [same_day_event, next_day_event]
        ),
        forecast_cycle_builder=forecast_cycle_builder,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert [event.market_event_id for event in forecast_cycle_builder.calls[0]["events"]] == [
        "london:evt-same-day"
    ]
    assert [cycle_input.event.market_event_id for cycle_input in runner._maintenance_cycle_inputs] == [
        "london:evt-same-day"
    ]


def test_env_driven_temperature_live_cycle_runner_builds_breakout_watchlist_from_same_day_wu_events() -> None:
    now = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    same_day_wu = _maintenance_watch_event(now, "london:evt-breakout").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    next_day_wu = same_day_wu.model_copy(
        update={
            "market_event_id": "london:evt-next-day",
            "target_date": date(2026, 4, 5),
        }
    )
    same_day_non_wu = same_day_wu.model_copy(
        update={
            "market_event_id": "london:evt-non-wu",
            "resolution_source": same_day_wu.resolution_source.model_copy(
                update={"source_name": "weather.gov"}
            ),
        }
    )
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithMaintenanceWatch(
            [same_day_wu, next_day_wu, same_day_non_wu]
        ),
        forecast_cycle_builder=_FakeForecastCycleBuilder(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert [watch.event.market_event_id for watch in runner._breakout_watch_inputs] == [
        "london:evt-breakout"
    ]


def test_env_driven_temperature_live_cycle_runner_skips_breakout_watchlist_when_disabled() -> None:
    now = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    same_day_wu = _maintenance_watch_event(now, "london:evt-breakout").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                    breakout_enabled=False,
                    pullback_enabled=False,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithMaintenanceWatch([same_day_wu]),
        forecast_cycle_builder=_FakeForecastCycleBuilder(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert runner._breakout_watch_inputs == []


def test_env_driven_temperature_live_cycle_runner_runs_breakout_poll_without_top_k() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout")
    city_profile = _city_profile()
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=signal_at,
    )
    session_service = _FakeMaintenanceSessionService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id={event.market_event_id: observation}
        ),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=event, city_profile=city_profile)
    ]

    runner._run_breakout_cycle(cycle_number=2, started_at=now)

    assert len(session_service.calls) == 1
    assert session_service.calls[0]["apply_top_k_selection"] is False
    assert len(session_service.calls[0]["cycle_inputs"]) == 1
    assert session_service.calls[0]["cycle_inputs"][0].breakout_only is True
    assert session_service.calls[0]["cycle_inputs"][0].breakout_signal_types == ("new_high",)
    assert session_service.calls[0]["cycle_inputs"][0].skip_inventory_maintenance is True
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == signal_at
    assert runner._last_breakout_poll_at == now


def test_env_driven_temperature_live_cycle_runner_runs_pullback_breakout_as_separate_signal() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout")
    city_profile = _city_profile()
    new_high_at = datetime(2026, 4, 4, 14, 0, 0, tzinfo=UTC)
    pullback_at = datetime(2026, 4, 4, 15, 30, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-pullback",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("21"),
        latest_observed_bucket_c=21,
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=new_high_at,
        first_pullback_seen=True,
        first_pullback_at=pullback_at,
    )
    session_service = _FakeMaintenanceSessionService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id={event.market_event_id: observation}
        ),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=event, city_profile=city_profile)
    ]
    runner._breakout_processed_signal_times = {
        f"{event.market_event_id}::new_high": new_high_at
    }

    runner._run_breakout_cycle(cycle_number=3, started_at=now)

    assert len(session_service.calls) == 1
    assert session_service.calls[0]["cycle_inputs"][0].breakout_signal_types == ("first_pullback",)
    assert runner._breakout_processed_signal_times[
        f"{event.market_event_id}::first_pullback"
    ] == pullback_at


def test_env_driven_temperature_live_cycle_runner_ignores_listed_wu_pullback_before_local_three_pm() -> None:
    pullback_at = datetime(2026, 4, 4, 13, 59, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-pullback-before-3pm",
        source_name="wunderground.com",
        status="success",
        target_date=date(2026, 4, 4),
        fetched_at=datetime(2026, 4, 4, 14, 5, 0, tzinfo=UTC),
        first_pullback_seen=True,
        first_pullback_at=pullback_at,
    )

    signals = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="london",
        timezone_name="Europe/London",
    )

    assert "first_pullback" not in signals


def test_env_driven_temperature_live_cycle_runner_uses_shanghai_specific_pullback_gate() -> None:
    pullback_at = datetime(2026, 4, 4, 6, 30, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-pullback-shanghai",
        source_name="wunderground.com",
        status="success",
        target_date=date(2026, 4, 4),
        fetched_at=datetime(2026, 4, 4, 6, 35, 0, tzinfo=UTC),
        first_pullback_seen=True,
        first_pullback_at=pullback_at,
    )

    signals = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="shanghai",
        timezone_name="Asia/Shanghai",
    )

    assert signals["first_pullback"] == pullback_at


def test_env_driven_temperature_live_cycle_runner_keeps_default_pullback_gate_for_unlisted_wu_city() -> None:
    pullback_at = datetime(2026, 4, 4, 21, 0, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-pullback-unlisted-city",
        source_name="wunderground.com",
        status="success",
        target_date=date(2026, 4, 4),
        fetched_at=datetime(2026, 4, 4, 21, 5, 0, tzinfo=UTC),
        first_pullback_seen=True,
        first_pullback_at=pullback_at,
    )

    signals = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="phoenix",
        timezone_name="America/Phoenix",
    )

    assert signals["first_pullback"] == pullback_at


def test_env_driven_temperature_live_cycle_runner_collect_breakout_signals_respects_signal_toggles() -> None:
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    pullback_at = datetime(2026, 4, 4, 15, 30, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-toggle",
        source_name="wunderground.com",
        status="success",
        target_date=date(2026, 4, 4),
        fetched_at=datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC),
        new_high_detected=True,
        new_high_at=signal_at,
        first_pullback_seen=True,
        first_pullback_at=pullback_at,
    )

    breakout_disabled = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="london",
        timezone_name="Europe/London",
        breakout_enabled=False,
    )
    pullback_disabled = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="london",
        timezone_name="Europe/London",
        pullback_enabled=False,
    )

    assert breakout_disabled == {"first_pullback": pullback_at}
    assert pullback_disabled == {"new_high": signal_at}


def test_env_driven_temperature_live_cycle_runner_uses_breakout_poll_interval_inside_maintenance() -> None:
    now = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=600,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=300,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = runner._last_forecast_cycle_at.astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._maintenance_cycle_inputs = [
        _maintenance_cycle_input(now).model_copy(
            update={
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            }
        )
    ]
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=_maintenance_watch_event(now, "london:evt-breakout"), city_profile=_city_profile())
    ]
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._next_cycle_mode = "t1_maintenance"

    assert runner.next_wait_seconds(datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)) == 60


def test_env_driven_temperature_live_cycle_runner_preserves_watchlist_across_maintenance_cycles() -> None:
    now = datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC)
    session_service = _FakeMaintenanceSessionService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        catalog_service=_FakeCatalogService(),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = runner._last_forecast_cycle_at.astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._next_cycle_mode = "t1_maintenance"
    runner._maintenance_cycle_inputs = [
        _maintenance_cycle_input(now).model_copy(
            update={
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            }
        ),
        _maintenance_cycle_input(now).model_copy(
            update={
                "event": _maintenance_watch_event(now, "london:evt-2"),
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            }
        ),
    ]

    runner._run_maintenance_cycle(cycle_number=2, started_at=now)

    assert len(session_service.calls) == 1
    assert len(session_service.calls[0]["cycle_inputs"]) == 2
    assert len(runner._maintenance_cycle_inputs) == 2
    assert all(cycle_input.maintenance_only for cycle_input in runner._maintenance_cycle_inputs)


def test_env_driven_temperature_live_cycle_runner_refreshes_forecast_before_maintenance_entry() -> None:
    now = datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC)
    session_service = _FakeMaintenanceSessionService()
    forecast_cycle_builder = _FakeBreakoutForecastCycleBuilder(observation_by_event_id={})
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        catalog_service=_FakeCatalogService(),
        forecast_cycle_builder=forecast_cycle_builder,
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = runner._last_forecast_cycle_at.astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._next_cycle_mode = "t1_maintenance"
    runner._maintenance_cycle_inputs = [
        _maintenance_cycle_input(now).model_copy(
            update={
                "city_profile": _city_profile(),
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            }
        )
    ]

    runner._run_maintenance_cycle(cycle_number=2, started_at=now)

    assert len(forecast_cycle_builder.calls) == 1
    cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert cycle_input.forecast_snapshot.forecast_snapshot_id == "forecast-london:evt-1"
    assert cycle_input.allow_ordinary_buy_no_entry_during_maintenance is True


def test_env_driven_temperature_live_cycle_runner_disables_maintenance_entry_when_refresh_fails() -> None:
    now = datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC)
    session_service = _FakeMaintenanceSessionService()
    forecast_cycle_builder = _FailingMaintenanceForecastCycleBuilder()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        catalog_service=_FakeCatalogService(),
        forecast_cycle_builder=forecast_cycle_builder,
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = runner._last_forecast_cycle_at.astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._next_cycle_mode = "t1_maintenance"
    runner._maintenance_cycle_inputs = [
        _maintenance_cycle_input(now).model_copy(
            update={
                "city_profile": _city_profile(),
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            }
        )
    ]

    runner._run_maintenance_cycle(cycle_number=2, started_at=now)

    assert len(forecast_cycle_builder.calls) == 1
    cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert cycle_input.allow_ordinary_buy_no_entry_during_maintenance is False


def test_env_driven_temperature_live_cycle_runner_prefers_maintenance_between_forecast_cycles(monkeypatch) -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC).astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._maintenance_cycle_inputs = [object()]
    runner._next_cycle_mode = "t1_maintenance"
    expected = TemperaturePaperCycleReport(
        cycle_number=2,
        started_at="2026-04-04T15:03:00+00:00",
        finished_at="2026-04-04T15:03:01+00:00",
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
        "pm_path_arb.app.temperature_live_daemon.utc_now",
        lambda: datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC),
    )

    assert runner.planned_discovery_mode(datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC)) == "t1_maintenance"
    assert runner.next_wait_seconds(datetime(2026, 4, 4, 15, 0, 1, tzinfo=UTC)) == 180

    report = runner.run_cycle(2)

    assert report.discovery_mode == "t1_maintenance"
    assert seen["cycle_number"] == 2


def test_env_driven_temperature_live_cycle_runner_reserves_cycle_boundary_for_global_scan() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC).astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._maintenance_cycle_inputs = [object()]
    runner._next_cycle_mode = "t1_maintenance"

    assert runner.next_wait_seconds(datetime(2026, 4, 4, 15, 9, 5, tzinfo=UTC)) == 55
    assert runner.planned_discovery_mode(datetime(2026, 4, 4, 15, 10, 0, tzinfo=UTC)) == "global_scan"


def test_env_driven_temperature_live_cycle_runner_runs_global_scan_immediately_after_crossing_cycle_boundary() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC).astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._maintenance_cycle_inputs = [object()]
    runner._next_cycle_mode = "t1_maintenance"

    assert runner.planned_discovery_mode(datetime(2026, 4, 4, 15, 10, 5, tzinfo=UTC)) == "global_scan"
    assert runner.next_wait_seconds(datetime(2026, 4, 4, 15, 10, 5, tzinfo=UTC)) == 0


def test_env_driven_temperature_live_cycle_runner_skips_breakout_when_global_scan_is_overdue(
    monkeypatch,
) -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._maintenance_hour_start = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC).astimezone().replace(
        minute=0,
        second=0,
        microsecond=0,
    )
    runner._maintenance_cycle_inputs = [object()]
    runner._next_cycle_mode = "t1_maintenance"
    seen = {"breakout_called": False}

    expected = TemperaturePaperCycleReport(
        cycle_number=2,
        started_at="2026-04-04T15:09:50+00:00",
        finished_at="2026-04-04T15:10:05+00:00",
        step_count=1,
        discovery_mode="t1_maintenance",
        configured_city_filter_count=1,
        global_top_k_buckets=10,
        resolved_city_count=0,
        eligible_event_count=1,
        rejected_event_count=0,
        warnings=[],
    )

    monkeypatch.setattr(
        runner,
        "_run_maintenance_cycle",
        lambda *, cycle_number, started_at: expected,
    )
    monkeypatch.setattr(runner, "_breakout_poll_due", lambda started_at: True)
    monkeypatch.setattr(
        runner,
        "_run_breakout_cycle",
        lambda *, cycle_number, started_at: seen.__setitem__("breakout_called", True),
    )
    timestamps = iter(
        [
            datetime(2026, 4, 4, 15, 9, 50, tzinfo=UTC),
            datetime(2026, 4, 4, 15, 10, 5, tzinfo=UTC),
        ]
    )
    monkeypatch.setattr("pm_path_arb.app.temperature_live_daemon.utc_now", lambda: next(timestamps))

    report = runner.run_cycle(2)

    assert report.discovery_mode == "t1_maintenance"
    assert seen["breakout_called"] is False


def test_env_driven_temperature_live_cycle_runner_carries_forward_next_day_anchor_states() -> None:
    automation_service = _FakeAutomationServiceWithNextDayAnchor()
    settlement_service = _FakeSettlementService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner.run_cycle(1)
    runner.run_cycle(2)

    assert automation_service.calls[0]["initial_next_day_no_anchor_states"] == {}
    assert "event-1" in automation_service.calls[1]["initial_next_day_no_anchor_states"]


def test_env_driven_temperature_live_cycle_runner_carries_forward_same_day_anchor_states() -> None:
    automation_service = _FakeAutomationServiceWithSameDayAnchor()
    settlement_service = _FakeSettlementService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner.run_cycle(1)
    runner.run_cycle(2)

    assert automation_service.calls[0]["initial_same_day_no_anchor_states"] == {}
    assert "event-1" in automation_service.calls[1]["initial_same_day_no_anchor_states"]


def test_env_driven_temperature_live_cycle_runner_reconciles_observed_open_orders_before_automation() -> None:
    automation_service = _FakeAutomationService()
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    observed = ObservedPortfolioState(
        open_order_ids=["exchange-observed-1"],
        open_orders=[
            ObservedOpenOrder(
                order_id="exchange-observed-1",
                token_id="token-1",
                side=Side.BUY,
                price=Decimal("0.85"),
                open_size=Decimal("15"),
            )
        ],
        generated_at=now,
    )
    reconciled_ledger = PaperExecutionLedger(
        open_orders={
            "exchange-observed-1": TemperatureOrder(
                order_id="exchange-observed-1",
                token_id="token-1",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="observed:token-1",
                price=Decimal("0.85"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    reconciliation_service = _FakeLiveReconciliationService(
        observed=observed,
        ledger_override=reconciled_ledger,
    )
    settlement_service = _FakeSettlementService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=reconciliation_service,
        settlement_service=settlement_service,
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner.run_cycle(1)

    assert "exchange-observed-1" in automation_service.calls[0]["initial_ledger"].open_orders
    assert automation_service.calls[0]["initial_exposure"].active_size("token-1") == Decimal("15")


def test_env_driven_temperature_live_cycle_runner_applies_settlement_feedback_to_positions() -> None:
    automation_service = _FakeAutomationService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeRedeemSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner.run_cycle(1)

    assert runner._ledger.positions["token-1"].status is PositionState.SETTLED
    assert runner._ledger.positions["token-1"].resolution_state is ResolutionState.REDEEMED
