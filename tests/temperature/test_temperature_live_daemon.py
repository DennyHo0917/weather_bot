from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import threading
import time
from types import SimpleNamespace

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType, Side
from pm_path_arb.app.temperature_live_daemon import (
    EnvDrivenTemperatureLiveCycleRunner,
    TemperatureLiveCycleReport,
    TemperatureLiveDaemonService,
    TemperatureLiveDaemonReport,
)
from pm_path_arb.app.temperature_paper_daemon import TemperaturePaperCycleReport
from pm_path_arb.app.temperature_paper_daemon import (
    TemperatureExecutionSummary,
    TemperatureIntentLogRow,
)
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.domain.entities.settlement import RedemptionTask, SettlementReport
from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.catalog import CatalogSnapshot, MarketRejectionReason, MarketRejectionRecord
from pm_path_arb.temperature.execution import (
    PaperExecutionBatchResult,
    PaperExecutionIntentResult,
    PaperExecutionLedger,
)
from pm_path_arb.temperature.execution.lifecycle import OrderLifecycleUpdate
from pm_path_arb.temperature.models import (
    ExecutionIntent,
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
    TemperatureSameDayNoAnchorState,
    TemperatureOrder,
    TemperatureRun,
)
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint, ResolutionSource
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
    TemperaturePaperDiscoveryResult,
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
    ExecutionIntentAction,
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
            breakout_universe_refresh_seconds=60,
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


class _FakeBackgroundBreakoutRunner(_FakeLiveRunner):
    def __init__(self) -> None:
        super().__init__()
        self.background_calls = 0

    def run_background_breakout_poll(self) -> None:
        self.background_calls += 1

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        time.sleep(0.05)
        return super().run_cycle(cycle_number)


class _FakeBackgroundBreakoutSummaryRunner(_FakeStructuredLiveRunner):
    def __init__(self) -> None:
        super().__init__()
        self.background_calls = 0

    def run_background_breakout_poll(self):
        self.background_calls += 1
        if self.background_calls == 1:
            return object()
        return None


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


class _FakeTelegramNotifier:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def send_cycle_update(self, *, summary: str, table: str | None = None) -> None:
        self.calls.append((summary, table))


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


class _FakeObservationResolutionService:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def apply(self, *, ledger, cycle_outputs, now):
        self.calls.append(
            {
                "ledger": ledger,
                "cycle_outputs": list(cycle_outputs),
                "now": now,
            }
        )
        return SimpleNamespace(ledger=ledger.model_copy(deep=True))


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


def _multi_bucket_breakout_event(now: datetime, market_event_id: str) -> TemperatureMarketEvent:
    event = _maintenance_watch_event(now, market_event_id)
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={"source_name": "wunderground.com"}
            )
        }
    )
    buckets: list[TemperatureBucketMarket] = []
    for temperature in (20, 21, 22, 23):
        buckets.append(
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temperature}",
                token_id=f"token-{temperature}",
                yes_token_id=f"token-{temperature}",
                no_token_id=f"token-{temperature}-no",
                condition_id=f"condition-{temperature}",
                raw_label=f"{temperature}C",
                bucket_label=f"{temperature}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(str(temperature)),
                upper_bound_c=Decimal(str(temperature)),
                best_bid=Decimal("0.10"),
                best_ask=Decimal("0.20"),
                no_best_bid=Decimal("0.80"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        )
    return event.model_copy(update={"buckets": buckets})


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
    def __init__(
        self,
        *,
        observation_by_event_id: dict[str, OfficialObservationSnapshot | None],
        observation_trading_guard_by_event_id: dict[str, tuple[bool, str | None, str | None]]
        | None = None,
    ) -> None:
        self.calls = []
        self._observation_by_event_id = observation_by_event_id
        self._observation_trading_guard_by_event_id = observation_trading_guard_by_event_id or {}

    def build_cycle_input(self, **kwargs) -> TemperaturePaperCycleInput:
        self.calls.append(kwargs)
        event = kwargs["event"]
        city = kwargs["city"]
        now = kwargs["now"]
        observation = self._observation_by_event_id.get(event.market_event_id)
        trading_ok, trading_reason, trading_details = self._observation_trading_guard_by_event_id.get(
            event.market_event_id,
            (True, None, None),
        )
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
                official_observation_trading_ok=trading_ok,
                official_observation_trading_reason=trading_reason,
                official_observation_trading_details=trading_details,
                built_at=now,
                freshness_ok=True,
                provider_disagreement_score=Decimal("0"),
            ),
            city_profile=city,
        )


class _FakeBreakoutNoaaObservationService:
    def __init__(self, *, observation_by_station_id: dict[str, OfficialObservationSnapshot]) -> None:
        self.calls: list[dict[str, object]] = []
        self._observation_by_station_id = {
            station_id.upper(): observation
            for station_id, observation in observation_by_station_id.items()
        }

    def fetch(self, *, request, built_at):
        del built_at
        station_id = str(request.resolution_source.station_id or "").strip().upper()
        self.calls.append(
            {
                "station_id": station_id,
                "source_name": request.resolution_source.source_name,
                "source_url": request.resolution_source.url,
            }
        )
        observation = self._observation_by_station_id.get(station_id)
        if observation is None:
            return None
        return observation.model_copy(deep=True)


class _ConcurrentBreakoutNoaaObservationService(_FakeBreakoutNoaaObservationService):
    def __init__(self, *, observation_by_station_id: dict[str, OfficialObservationSnapshot]) -> None:
        super().__init__(observation_by_station_id=observation_by_station_id)
        self.concurrent_hits = 0
        self._active_calls = 0
        self._lock = threading.Lock()

    def fetch(self, *, request, built_at):
        with self._lock:
            self._active_calls += 1
            if self._active_calls >= 2:
                self.concurrent_hits += 1
        try:
            time.sleep(0.05)
            return super().fetch(request=request, built_at=built_at)
        finally:
            with self._lock:
                self._active_calls -= 1


class _FakeBreakoutNoaaForecastService:
    def __init__(
        self,
        *,
        observation_service: _FakeBreakoutNoaaObservationService,
        trading_guard: tuple[bool, str | None, str | None] = (True, None, None),
    ) -> None:
        self._observation_service = observation_service
        self._trading_guard = trading_guard
        self.guard_calls: list[dict[str, object]] = []

    def _assess_official_observation_trading_guard(
        self,
        *,
        request,
        config,
        built_at,
        official_observation,
    ) -> tuple[bool, str | None, str | None]:
        del config
        self.guard_calls.append(
            {
                "request": request,
                "built_at": built_at,
                "official_observation": official_observation,
            }
        )
        return self._trading_guard


class _ConcurrentBreakoutForecastCycleBuilder(_FakeBreakoutForecastCycleBuilder):
    def __init__(self, *, observation_by_event_id: dict[str, OfficialObservationSnapshot | None]) -> None:
        super().__init__(observation_by_event_id=observation_by_event_id)
        self.concurrent_hits = 0
        self._active_calls = 0
        self._lock = threading.Lock()

    def build_cycle_input(self, **kwargs) -> TemperaturePaperCycleInput:
        with self._lock:
            self._active_calls += 1
            if self._active_calls >= 2:
                self.concurrent_hits += 1
        try:
            time.sleep(0.02)
            return super().build_cycle_input(**kwargs)
        finally:
            with self._lock:
                self._active_calls -= 1


class _PartiallyBlockingBreakoutForecastCycleBuilder(_FakeBreakoutForecastCycleBuilder):
    def __init__(
        self,
        *,
        observation_by_event_id: dict[str, OfficialObservationSnapshot | None],
        blocked_event_id: str,
    ) -> None:
        super().__init__(observation_by_event_id=observation_by_event_id)
        self._blocked_event_id = blocked_event_id
        self.release = threading.Event()

    def build_cycle_input(self, **kwargs) -> TemperaturePaperCycleInput:
        event = kwargs["event"]
        if event.market_event_id == self._blocked_event_id:
            self.release.wait(timeout=0.5)
        return super().build_cycle_input(**kwargs)


class _FakeOrderBookCache:
    def __init__(
        self,
        books_by_token_id: dict[str, tuple[Decimal | None, Decimal | None]],
        *,
        levels_by_token_id: dict[str, dict[str, list[tuple[Decimal, Decimal]]]] | None = None,
        fee_rates_by_token_id: dict[str, Decimal] | None = None,
        stale_tokens: set[str] | None = None,
        prefetch_error: Exception | None = None,
    ) -> None:
        self.prefetch_calls: list[dict[str, object]] = []
        self.get_calls: list[str] = []
        self.fee_rate_calls: list[str] = []
        self.stale_checks: list[dict[str, object]] = []
        self._books_by_token_id = books_by_token_id
        self._levels_by_token_id = levels_by_token_id or {}
        self._fee_rates_by_token_id = fee_rates_by_token_id or {}
        self._stale_tokens = stale_tokens or set()
        self._prefetch_error = prefetch_error

    def prefetch(
        self,
        token_ids,
        *,
        refresh: bool = False,
        allow_individual_fallback: bool = True,
    ) -> None:
        self.prefetch_calls.append(
            {
                "token_ids": list(token_ids),
                "refresh": refresh,
                "allow_individual_fallback": allow_individual_fallback,
            }
        )
        if self._prefetch_error is not None:
            raise self._prefetch_error

    def get(self, token_id: str, *, refresh: bool = False):
        del refresh
        self.get_calls.append(token_id)
        best_bid, best_ask = self._books_by_token_id[token_id]
        levels = self._levels_by_token_id.get(token_id, {})
        bids = [
            SimpleNamespace(price=price, quantity=quantity)
            for price, quantity in levels.get("bids", [])
        ]
        asks = [
            SimpleNamespace(price=price, quantity=quantity)
            for price, quantity in levels.get("asks", [])
        ]
        return SimpleNamespace(
            best_bid=best_bid,
            best_ask=best_ask,
            orderbook=SimpleNamespace(bids=bids, asks=asks),
        )

    def get_cached(self, token_id: str):
        self.get_calls.append(token_id)
        best_bid, best_ask = self._books_by_token_id[token_id]
        levels = self._levels_by_token_id.get(token_id, {})
        bids = [
            SimpleNamespace(price=price, quantity=quantity)
            for price, quantity in levels.get("bids", [])
        ]
        asks = [
            SimpleNamespace(price=price, quantity=quantity)
            for price, quantity in levels.get("asks", [])
        ]
        return SimpleNamespace(
            best_bid=best_bid,
            best_ask=best_ask,
            orderbook=SimpleNamespace(bids=bids, asks=asks),
        )

    def is_stale(self, token_id: str, max_age_ms: int) -> bool:
        self.stale_checks.append({"token_id": token_id, "max_age_ms": max_age_ms})
        return token_id in self._stale_tokens

    def ensure_fee_rate_bps(self, token_id: str) -> Decimal:
        self.fee_rate_calls.append(token_id)
        return self._fee_rates_by_token_id.get(token_id, Decimal("0"))

    def export_payloads(self, token_ids) -> list[dict[str, object]]:
        payloads: list[dict[str, object]] = []
        for token_id in token_ids:
            if token_id not in self._books_by_token_id:
                continue
            levels = self._levels_by_token_id.get(token_id, {})
            payloads.append(
                {
                    "market": f"market-{token_id}",
                    "asset_id": token_id,
                    "timestamp": "1710000000000",
                    "min_order_size": "1",
                    "tick_size": "0.01",
                    "neg_risk": False,
                    "bids": [
                        {"price": str(price), "size": str(quantity)}
                        for price, quantity in levels.get("bids", [])
                    ],
                    "asks": [
                        {"price": str(price), "size": str(quantity)}
                        for price, quantity in levels.get("asks", [])
                    ],
                }
            )
        return payloads


class _FakeBreakoutOrderBookWs:
    def __init__(self, *, poll_batches: list[list[dict[str, object]]] | None = None) -> None:
        self.connect_calls = 0
        self.subscribe_calls: list[list[str]] = []
        self.subscribe_more_calls: list[list[str]] = []
        self.unsubscribe_calls: list[list[str]] = []
        self.poll_calls: list[dict[str, object]] = []
        self.close_calls = 0
        self._poll_batches = list(poll_batches or [])

    def connect(self) -> None:
        self.connect_calls += 1

    def subscribe_orderbooks(self, token_ids: list[str]) -> None:
        self.subscribe_calls.append(list(token_ids))

    def subscribe_more(self, token_ids: list[str]) -> None:
        self.subscribe_more_calls.append(list(token_ids))

    def unsubscribe(self, token_ids: list[str]) -> None:
        self.unsubscribe_calls.append(list(token_ids))

    def poll_messages(self, max_messages: int = 50, timeout_s: float = 0.1) -> list[dict[str, object]]:
        self.poll_calls.append({"max_messages": max_messages, "timeout_s": timeout_s})
        if not self._poll_batches:
            return []
        return self._poll_batches.pop(0)

    def close(self) -> None:
        self.close_calls += 1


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


class _FakeAutomationServiceWithGlobalBreakoutDiscovery:
    def __init__(self, events: list[TemperatureMarketEvent]) -> None:
        self.global_discovery_calls = 0
        self._events = events

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        raise AssertionError("run_once should not be called during breakout-only polling")

    def _run_global_discovery(self):
        self.global_discovery_calls += 1
        city_profile = _city_profile()
        city_result = TemperatureAutomationCityResult(
            requested_name=city_profile.requested_name or city_profile.display_name,
            status="resolved",
            city_profile=city_profile,
        )
        snapshot = CatalogSnapshot(
            city_key=city_profile.city_key,
            eligible_events=list(self._events),
        )
        return [city_result], {city_profile.city_key: city_profile}, [snapshot], list(self._events)


class _FakeAutomationServiceWithLightBreakoutDiscovery:
    def __init__(self, events: list[TemperatureMarketEvent]) -> None:
        self.breakout_discovery_calls = 0
        self.global_discovery_calls = 0
        self._events = events

    def discover_breakout_universe(self, **kwargs) -> TemperaturePaperDiscoveryResult:
        del kwargs
        self.breakout_discovery_calls += 1
        city_profile = _city_profile()
        city_result = TemperatureAutomationCityResult(
            requested_name=city_profile.requested_name or city_profile.display_name,
            status="resolved",
            city_profile=city_profile,
        )
        snapshot = CatalogSnapshot(
            city_key=city_profile.city_key,
            eligible_events=list(self._events),
        )
        return TemperaturePaperDiscoveryResult(
            city_results=[city_result],
            cities_by_key={city_profile.city_key: city_profile},
            catalog_snapshots=[snapshot],
            eligible_events=list(self._events),
        )

    def _run_global_discovery(self):
        self.global_discovery_calls += 1
        raise AssertionError("global discovery should not be used when breakout discovery is available")


class _FailingBreakoutDiscoveryAutomationService:
    def __init__(self) -> None:
        self.breakout_discovery_calls = 0
        self.global_discovery_calls = 0

    def discover_breakout_universe(self, **kwargs) -> TemperaturePaperDiscoveryResult:
        del kwargs
        self.breakout_discovery_calls += 1
        raise RuntimeError("discovery_unavailable")

    def _run_global_discovery(self):
        self.global_discovery_calls += 1
        raise AssertionError("global discovery should not be used when breakout discovery is available")


class _BlockingDiscoveryAutomationService:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def discover_once(self, **kwargs) -> TemperaturePaperDiscoveryResult:
        del kwargs
        self.entered.set()
        assert self.release.wait(timeout=2)
        return TemperaturePaperDiscoveryResult()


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


class _FakeBreakoutExecutionSessionService(_FakeMaintenanceSessionService):
    def __init__(self, *, submit_entry: bool) -> None:
        super().__init__()
        self.submit_entry = submit_entry

    def run_session(self, **kwargs):
        self.calls.append(kwargs)
        now = kwargs["now"]
        initial_ledger = kwargs["initial_ledger"]
        initial_exposure = kwargs["initial_exposure"]
        outputs = []
        for cycle_input in kwargs["cycle_inputs"]:
            execution_result = PaperExecutionBatchResult(
                ledger=initial_ledger.model_copy(deep=True),
                intent_results=[],
            )
            if self.submit_entry:
                token_id = cycle_input.event.buckets[0].no_token_id or cycle_input.event.buckets[0].primary_yes_token_id
                intent = ExecutionIntent(
                    intent_id=f"{cycle_input.event.market_event_id}:breakout:create",
                    action=ExecutionIntentAction.CREATE,
                    token_id=token_id,
                    side=Side.BUY,
                    candidate_id=f"{cycle_input.event.market_event_id}:candidate",
                    price=Decimal("0.91"),
                    size=Decimal("5"),
                    reason="buy_no_same_day_new_high_breakout_entry",
                    created_at=now,
                )
                order = TemperatureOrder(
                    order_id=intent.intent_id,
                    token_id=token_id,
                    side=Side.BUY,
                    status=TemperatureOrderState.RESTING,
                    candidate_id=intent.candidate_id,
                    price=Decimal("0.91"),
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
                                entity_id=order.order_id,
                                from_state="submitting",
                                to_state="resting",
                                trigger="acknowledge_resting",
                                ts_utc=now,
                            )
                        ],
                    )
                ]
                execution_result = PaperExecutionBatchResult(
                    ledger=initial_ledger.model_copy(deep=True),
                    intent_results=[
                        PaperExecutionIntentResult(
                            intent=intent,
                            order=order,
                            order_transitions=transitions,
                            filled=False,
                        )
                    ],
                )
            outputs.append(
                SimpleNamespace(
                    cycle_input=cycle_input,
                    execution_result=execution_result,
                )
            )
        return SimpleNamespace(
            batch_result=SimpleNamespace(
                outputs=outputs,
                ledger=initial_ledger.model_copy(deep=True),
                exposure=initial_exposure.model_copy(deep=True),
            ),
            same_day_no_anchor_states={},
        )


class _FakeSplitForecastSessionService(_FakeMaintenanceSessionService):
    def build_forecast_t1_steps(self, **kwargs):
        del kwargs
        return []

    def run_timeline(self, **kwargs) -> TemperaturePaperSessionResult:
        now = kwargs["steps"][0].at if kwargs["steps"] else datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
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


def test_temperature_live_daemon_starts_background_breakout_watcher(monkeypatch) -> None:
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
    runner = _FakeBackgroundBreakoutRunner()
    daemon = TemperatureLiveDaemonService(cycle_runner=runner, stop_event=threading.Event())

    report = daemon.run(max_cycles=1)

    assert report.cycle_count == 1
    assert runner.background_calls >= 1


def test_temperature_live_daemon_merges_background_breakout_orders_into_telegram_summary(
    monkeypatch,
) -> None:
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
    monkeypatch.setattr(
        "pm_path_arb.app.temperature_live_daemon.build_temperature_execution_summary",
        lambda session_result: TemperatureExecutionSummary(
            approved_buy_no_count=1,
            submitted_entry_count=1,
            intent_rows=[
                TemperatureIntentLogRow(
                    market_name="Lagos 2026-04-21",
                    local_time="2026-04-21 18:15",
                    direction="买NO",
                    bucket_label="≤28°C",
                    price="0.967",
                    shares="50",
                    predicted_temperature="33°C",
                    execution_status="已提交",
                )
            ],
        ),
    )
    telegram = _FakeTelegramNotifier()
    runner = _FakeBackgroundBreakoutSummaryRunner()
    daemon = TemperatureLiveDaemonService(
        cycle_runner=runner,
        stop_event=threading.Event(),
        telegram_notifier=telegram,
        report_model=TemperatureLiveDaemonReport,
    )

    report = daemon.run(max_cycles=1)

    assert report.cycle_count == 1
    assert runner.background_calls >= 1
    assert len(telegram.calls) == 1
    summary, table = telegram.calls[0]
    assert "NO 获批 1 条" in summary
    assert "入场提交 1 条/成交 0 条" in summary
    assert table is not None
    assert "Lagos 2026-04-21" in table
    assert "已提交" in table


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
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_universe_refresh_seconds=60,
        ),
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
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_universe_refresh_seconds=60,
        ),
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


def test_env_driven_temperature_live_cycle_runner_attaches_tradable_balance_to_exposure() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
        trading_client=_FakeTradingClient(
            {
                "balance": "84960976",
                "allowances": {"default": "0"},
            }
        ),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
        runtime_config=SimpleNamespace(
            trading=SimpleNamespace(
                use_available_balance=True,
                min_cash_buffer_usd=Decimal("25"),
            )
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    exposure = runner._with_live_available_balance(TemperatureExposureSnapshot())

    assert exposure.available_balance_usd == Decimal("59.960976")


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


def test_env_driven_temperature_live_cycle_runner_excludes_blacklisted_events_from_maintenance_watchlist() -> None:
    now = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    events = [
        _maintenance_watch_event(now, "london:evt-1"),
        _maintenance_watch_event(now, "london:evt-2"),
    ]
    forecast_cycle_builder = _FakeForecastCycleBuilder()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "universe": TemperatureUniverseConfig(
                    target_cities=["london"],
                    blacklist_cities=[" LONDON "],
                ),
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                ),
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

    assert forecast_cycle_builder.calls == []
    assert runner._maintenance_cycle_inputs == []


def test_env_driven_temperature_live_cycle_runner_blocks_future_day_watch_events_until_event_local_midnight() -> None:
    now = datetime(2026, 4, 3, 23, 0, 0, tzinfo=UTC)
    same_day_event = _maintenance_watch_event(now, "london:evt-same-day")
    future_day_event = same_day_event.model_copy(
        update={
            "market_event_id": "london:evt-future-day",
            "event_id": "evt-london:evt-future-day",
            "event_slug": "london:evt-future-day",
            "target_date": date(2026, 4, 5),
        }
    )
    forecast_cycle_builder = _FakeForecastCycleBuilder()
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "universe": TemperatureUniverseConfig(target_cities=["london"], max_days_ahead=1),
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=True,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithMaintenanceWatch(
            [same_day_event, future_day_event]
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
    future_day_wu = same_day_wu.model_copy(
        update={
            "market_event_id": "london:evt-future-day",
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
            [same_day_wu, future_day_wu, same_day_non_wu]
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


def test_env_driven_temperature_live_cycle_runner_excludes_blacklisted_events_from_breakout_watchlist() -> None:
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
                "universe": TemperatureUniverseConfig(
                    target_cities=["london"],
                    blacklist_cities=["london"],
                ),
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                ),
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
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
        settlement_service=_FakeSettlementService(),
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

    assert stack.forecast_cycle_builder.calls[0]["official_observation_only"] is True
    assert len(session_service.calls) == 1
    assert session_service.calls[0]["apply_top_k_selection"] is False
    assert len(session_service.calls[0]["cycle_inputs"]) == 1
    assert session_service.calls[0]["cycle_inputs"][0].allow_buy_yes is False
    assert session_service.calls[0]["cycle_inputs"][0].breakout_only is True
    assert session_service.calls[0]["cycle_inputs"][0].breakout_signal_types == ("new_high",)
    assert session_service.calls[0]["cycle_inputs"][0].skip_inventory_maintenance is True
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == signal_at
    assert runner._last_breakout_poll_at == now


def test_env_driven_temperature_live_cycle_runner_prefers_noaa_breakout_signal_when_available() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-noaa-priority")
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    city_profile = _city_profile()
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-priority-wu",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("21"),
        observed_high_bucket_c=21,
        latest_observed_temp_c=Decimal("21"),
        latest_observed_bucket_c=21,
        prior_observed_high_bucket_c=21,
        new_high_detected=False,
        new_high_at=None,
    )
    noaa_signal_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    noaa_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-priority-noaa",
        source_name="weather.gov",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=noaa_signal_at,
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(
        observation_by_station_id={"EGLL": noaa_observation}
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
            observation_by_event_id={event.market_event_id: wu_observation}
        ),
        forecast_service=forecast_service,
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

    assert len(noaa_observation_service.calls) == 1
    assert noaa_observation_service.calls[0]["station_id"] == "EGLL"
    assert noaa_observation_service.calls[0]["source_name"] == "weather.gov"
    assert len(forecast_service.guard_calls) == 1
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == noaa_signal_at
    assert len(session_service.calls) == 1
    submitted_cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert submitted_cycle_input.forecast_snapshot.official_observation is not None
    assert submitted_cycle_input.forecast_snapshot.official_observation.source_name == "weather.gov"


def test_env_driven_temperature_live_cycle_runner_skips_noaa_breakout_when_baseline_guard_paused() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-noaa-guard-paused")
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    city_profile = _city_profile()
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-guard-paused-wu",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("21"),
        observed_high_bucket_c=21,
        latest_observed_temp_c=Decimal("21"),
        latest_observed_bucket_c=21,
        prior_observed_high_bucket_c=21,
        new_high_detected=False,
        new_high_at=None,
    )
    noaa_signal_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    noaa_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-guard-paused-noaa",
        source_name="weather.gov",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=noaa_signal_at,
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(
        observation_by_station_id={"EGLL": noaa_observation}
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
            observation_by_event_id={event.market_event_id: wu_observation},
            observation_trading_guard_by_event_id={
                event.market_event_id: (
                    False,
                    "official_observation_unavailable_after_guard",
                    "official observation feed unavailable after local guard time 11:00",
                )
            },
        ),
        forecast_service=forecast_service,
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

    assert len(noaa_observation_service.calls) == 1
    assert len(forecast_service.guard_calls) == 1
    assert session_service.calls == []
    assert f"{event.market_event_id}::new_high" not in runner._breakout_processed_signal_times
    assert runner._last_breakout_poll_at == now


def test_env_driven_temperature_live_cycle_runner_uses_wu_snapshot_downstream_after_noaa_trigger() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-noaa-downstream")
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    city_profile = _city_profile()
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-downstream-wu",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("21"),
        observed_high_bucket_c=21,
        latest_observed_temp_c=Decimal("21"),
        latest_observed_bucket_c=21,
        prior_observed_high_bucket_c=21,
        new_high_detected=False,
        new_high_at=None,
    )
    noaa_signal_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    noaa_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-downstream-noaa",
        source_name="weather.gov",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=noaa_signal_at,
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(
        observation_by_station_id={"EGLL": noaa_observation}
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
    observation_resolution_service = _FakeObservationResolutionService()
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
            observation_by_event_id={event.market_event_id: wu_observation}
        ),
        forecast_service=forecast_service,
        session_service=session_service,
        observation_resolution_service=observation_resolution_service,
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
    submitted_cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert submitted_cycle_input.forecast_snapshot.official_observation is not None
    assert submitted_cycle_input.forecast_snapshot.official_observation.source_name == "weather.gov"
    assert len(observation_resolution_service.calls) == 1
    resolution_cycle_output = observation_resolution_service.calls[0]["cycle_outputs"][0]
    resolution_observation = resolution_cycle_output.cycle_input.forecast_snapshot.official_observation
    assert resolution_observation is not None
    assert resolution_observation.source_name == "wunderground.com"
    assert len(runner._maintenance_cycle_inputs) == 1
    maintenance_observation = runner._maintenance_cycle_inputs[0].forecast_snapshot.official_observation
    assert maintenance_observation is not None
    assert maintenance_observation.source_name == "wunderground.com"


def test_env_driven_temperature_live_cycle_runner_falls_back_to_wu_signal_when_noaa_unavailable() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-noaa-fallback")
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    city_profile = _city_profile()
    wu_signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-noaa-fallback-wu",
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
        new_high_at=wu_signal_at,
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(observation_by_station_id={})
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
            observation_by_event_id={event.market_event_id: wu_observation}
        ),
        forecast_service=forecast_service,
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

    assert len(noaa_observation_service.calls) == 1
    assert forecast_service.guard_calls == []
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == wu_signal_at
    assert len(session_service.calls) == 1
    submitted_cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert submitted_cycle_input.forecast_snapshot.official_observation is not None
    assert submitted_cycle_input.forecast_snapshot.official_observation.source_name == "wunderground.com"


def test_env_driven_temperature_live_cycle_runner_ignores_blacklisted_breakout_watch_inputs() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-blacklisted")
    city_profile = _city_profile()
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-blacklisted",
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
    forecast_cycle_builder = _FakeBreakoutForecastCycleBuilder(
        observation_by_event_id={event.market_event_id: observation}
    )
    stack = SimpleNamespace(
        strategy_config=_strategy_config().model_copy(
            update={
                "universe": TemperatureUniverseConfig(
                    target_cities=["london"],
                    blacklist_cities=["LONDON"],
                ),
                "execution": TemperatureExecutionConfig(
                    t1_seconds=180,
                    buy_yes=False,
                    buy_no=True,
                ),
            }
        ),
        forecast_cycle_builder=forecast_cycle_builder,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    assert runner._prepare_breakout_session(started_at=now) is None
    assert forecast_cycle_builder.calls == []


def test_env_driven_temperature_live_cycle_runner_logs_new_breakout_observation_once() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-observation-log")
    city_profile = _city_profile()
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-log",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_ref=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_temp_ref=Decimal("22"),
        latest_observed_bucket_c=22,
        new_high_detected=True,
        new_high_at=datetime(2026, 4, 4, 15, 34, 0, tzinfo=UTC),
        hourly_points=[
            HourlyTemperaturePoint(
                ts_utc=datetime(2026, 4, 4, 15, 34, 0, tzinfo=UTC),
                temp_c=Decimal("22"),
                temp_ref=Decimal("22"),
                reference_unit="C",
            )
        ],
    )
    logger = _FakeLogger()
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
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
        logger=logger,
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    assert runner._prepare_breakout_session(started_at=now) is not None
    assert runner._prepare_breakout_session(started_at=now + timedelta(seconds=1)) is not None
    assert [
        message for message in logger.messages if message.startswith("breakout 观测更新：")
    ] == [
        "breakout 观测更新：London 2026-04-04 最新=22°C 最高=22°C 最新点=2026-04-04T15:34:00+00:00"
    ]


def test_env_driven_temperature_live_cycle_runner_logs_f_market_breakout_observation_with_c_fallback() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    base_event = _maintenance_watch_event(now, "london:evt-breakout-observation-log-f")
    event = base_event.model_copy(
        update={
            "resolution_source": base_event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            ),
            "buckets": [
                base_event.buckets[0].model_copy(
                    update={
                        "raw_label": "68F",
                        "bucket_label": "68F",
                        "reference_unit": "F",
                    }
                )
            ],
        }
    )
    city_profile = _city_profile()
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-log-f-wu",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("19"),
        observed_high_bucket_c=19,
        latest_observed_temp_c=Decimal("19"),
        latest_observed_bucket_c=19,
        new_high_detected=False,
        new_high_at=None,
    )
    noaa_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-log-f-noaa",
        source_name="weather.gov",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        reference_unit="C",
        observed_high_c=Decimal("20"),
        observed_high_ref=Decimal("20"),
        observed_high_bucket_c=20,
        latest_observed_temp_c=Decimal("20"),
        latest_observed_temp_ref=Decimal("20"),
        latest_observed_bucket_c=20,
        prior_observed_high_bucket_c=19,
        new_high_detected=True,
        new_high_at=datetime(2026, 4, 4, 15, 34, 0, tzinfo=UTC),
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(
        observation_by_station_id={"EGLL": noaa_observation}
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    logger = _FakeLogger()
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
            observation_by_event_id={event.market_event_id: wu_observation}
        ),
        forecast_service=forecast_service,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
        logger=logger,
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    assert runner._prepare_breakout_session(started_at=now) is not None
    assert any(
        "最新=68°F 最高=68°F" in message
        for message in logger.messages
        if message.startswith("breakout 观测更新：")
    )


def test_env_driven_temperature_live_cycle_runner_logs_breakout_submission_bucket() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-log-order")
    city_profile = _city_profile()
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-log-order",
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
        new_high_at=datetime(2026, 4, 4, 15, 34, 0, tzinfo=UTC),
    )
    logger = _FakeLogger()
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
        logger=logger,
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]
    prepared = runner._prepare_breakout_session(started_at=now)

    assert prepared is not None
    assert runner._execute_prepared_breakout_session(
        prepared_session=prepared,
        started_at=now,
    ) is not None
    assert any(
        message.startswith("breakout 下单：London 2026-04-04 bucket=21°C")
        for message in logger.messages
    )


def test_env_driven_temperature_live_cycle_runner_does_not_wait_for_slow_breakout_city() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    fast_event = _maintenance_watch_event(now, "london:evt-breakout-fast")
    slow_event = _maintenance_watch_event(now, "jakarta:evt-breakout-slow").model_copy(
        update={
            "city_key": "jakarta",
            "display_name": "Jakarta",
            "timezone": "Asia/Jakarta",
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 34, 0, tzinfo=UTC)
    observation_by_event_id = {
        fast_event.market_event_id: OfficialObservationSnapshot(
            observation_id="obs-breakout-fast",
            source_name="wunderground.com",
            status="success",
            target_date=fast_event.target_date,
            fetched_at=now,
            observed_high_c=Decimal("22"),
            observed_high_bucket_c=22,
            latest_observed_temp_c=Decimal("22"),
            latest_observed_bucket_c=22,
            prior_observed_high_bucket_c=21,
            new_high_detected=True,
            new_high_at=signal_at,
        ),
        slow_event.market_event_id: OfficialObservationSnapshot(
            observation_id="obs-breakout-slow",
            source_name="wunderground.com",
            status="success",
            target_date=slow_event.target_date,
            fetched_at=now,
            observed_high_c=Decimal("22"),
            observed_high_bucket_c=22,
            latest_observed_temp_c=Decimal("22"),
            latest_observed_bucket_c=22,
            prior_observed_high_bucket_c=21,
            new_high_detected=True,
            new_high_at=signal_at,
        ),
    }
    forecast_cycle_builder = _PartiallyBlockingBreakoutForecastCycleBuilder(
        observation_by_event_id=observation_by_event_id,
        blocked_event_id=slow_event.market_event_id,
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
        forecast_cycle_builder=forecast_cycle_builder,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
        logger=_FakeLogger(),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=fast_event, city_profile=_city_profile()),
        SimpleNamespace(
            event=slow_event,
            city_profile=_city_profile().model_copy(
                update={
                    "city_key": "jakarta",
                    "display_name": "Jakarta",
                    "timezone": "Asia/Jakarta",
                }
            ),
        ),
    ]

    prepared_fast_only = runner._prepare_breakout_session(started_at=now)

    assert prepared_fast_only is not None
    assert [cycle_input.event.market_event_id for cycle_input in prepared_fast_only.cycle_inputs] == [
        fast_event.market_event_id
    ]
    runner._breakout_processed_signal_times[f"{fast_event.market_event_id}::new_high"] = signal_at

    forecast_cycle_builder.release.set()
    prepared_slow_later = runner._prepare_breakout_session(started_at=now + timedelta(seconds=1))

    assert prepared_slow_later is not None
    assert [cycle_input.event.market_event_id for cycle_input in prepared_slow_later.cycle_inputs] == [
        slow_event.market_event_id
    ]


def test_env_driven_temperature_live_cycle_runner_backs_off_failed_breakout_observation_fetches() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "jakarta:evt-breakout-backoff")
    city_profile = _city_profile().model_copy(
        update={
            "city_key": event.city_key,
            "display_name": event.display_name,
            "timezone": event.timezone,
        }
    )
    failed_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-failed",
        source_name="wunderground.com",
        status="failed",
        target_date=event.target_date,
        fetched_at=now,
        metadata={"reason": "wunderground_observation_not_yet_available"},
    )
    forecast_cycle_builder = _FakeBreakoutForecastCycleBuilder(
        observation_by_event_id={event.market_event_id: failed_observation}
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
        forecast_cycle_builder=forecast_cycle_builder,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
        logger=_FakeLogger(),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    assert runner._prepare_breakout_session(started_at=now) is None
    assert runner._prepare_breakout_session(started_at=now + timedelta(seconds=1)) is None
    assert runner._prepare_breakout_session(started_at=now + timedelta(seconds=31)) is None
    assert len(forecast_cycle_builder.calls) == 2


def test_env_driven_temperature_live_cycle_runner_only_consumes_breakout_signal_after_submission() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-no-submit")
    city_profile = _city_profile()
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-no-submit",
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
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=False)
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
    assert f"{event.market_event_id}::new_high" not in runner._breakout_processed_signal_times
    assert runner._maintenance_cycle_inputs == []
    assert runner._last_breakout_poll_at == now


def test_env_driven_temperature_live_cycle_runner_promotes_submitted_breakout_to_maintenance() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-maintenance")
    city_profile = _city_profile()
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-maintenance",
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
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == signal_at
    assert len(runner._maintenance_cycle_inputs) == 1
    assert runner._maintenance_cycle_inputs[0].event.market_event_id == event.market_event_id
    assert runner._maintenance_cycle_inputs[0].maintenance_only is True
    assert runner._maintenance_cycle_inputs[0].allow_ordinary_buy_no_entry_during_maintenance is False
    assert runner._maintenance_cycle_inputs[0].skip_inventory_maintenance is False
    assert runner._next_cycle_mode == "t1_maintenance"
    assert runner._last_forecast_cycle_at == now
    assert runner._maintenance_hour_start == now.astimezone().replace(
        minute=(now.astimezone().minute // 10) * 10,
        second=0,
        microsecond=0,
    )


def test_env_driven_temperature_live_cycle_runner_runs_background_breakout_poll() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-background",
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
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([event])
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
    reconciliation_service = _FakeLiveReconciliationService()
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
        automation_service=automation_service,
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id={event.market_event_id: observation}
        ),
        session_service=session_service,
        live_reconciliation_service=reconciliation_service,
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)

    from pm_path_arb.app import temperature_live_daemon as live_daemon_module

    original_utc_now = live_daemon_module.utc_now
    live_daemon_module.utc_now = lambda: now
    try:
        runner.run_background_breakout_poll()
    finally:
        live_daemon_module.utc_now = original_utc_now

    assert automation_service.global_discovery_calls == 1
    assert len(session_service.calls) == 1
    assert session_service.calls[0]["cycle_inputs"][0].breakout_only is True
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == signal_at
    assert runner._last_breakout_poll_at == now
    assert len(reconciliation_service.calls) == 1


def test_env_driven_temperature_live_cycle_runner_builds_breakout_observations_concurrently() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    first_event = _maintenance_watch_event(now, "london:evt-breakout-1").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-1",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    second_event = _maintenance_watch_event(now, "london:evt-breakout-2").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-2",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation_by_event_id = {
        first_event.market_event_id: OfficialObservationSnapshot(
            observation_id="obs-breakout-1",
            source_name="wunderground.com",
            status="success",
            target_date=first_event.target_date,
            fetched_at=now,
            observed_high_c=Decimal("22"),
            observed_high_bucket_c=22,
            latest_observed_temp_c=Decimal("22"),
            latest_observed_bucket_c=22,
            prior_observed_high_bucket_c=21,
            new_high_detected=True,
            new_high_at=signal_at,
        ),
        second_event.market_event_id: OfficialObservationSnapshot(
            observation_id="obs-breakout-2",
            source_name="wunderground.com",
            status="success",
            target_date=second_event.target_date,
            fetched_at=now,
            observed_high_c=Decimal("22"),
            observed_high_bucket_c=22,
            latest_observed_temp_c=Decimal("22"),
            latest_observed_bucket_c=22,
            prior_observed_high_bucket_c=21,
            new_high_detected=True,
            new_high_at=signal_at,
        ),
    }
    forecast_cycle_builder = _ConcurrentBreakoutForecastCycleBuilder(
        observation_by_event_id=observation_by_event_id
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
        forecast_cycle_builder=forecast_cycle_builder,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=first_event, city_profile=_city_profile()),
        SimpleNamespace(event=second_event, city_profile=_city_profile()),
    ]

    prepared_session = runner._prepare_breakout_session(started_at=now)

    assert prepared_session is not None
    assert len(prepared_session.cycle_inputs) == 2
    assert [cycle_input.event.market_event_id for cycle_input in prepared_session.cycle_inputs] == [
        first_event.market_event_id,
        second_event.market_event_id,
    ]
    assert forecast_cycle_builder.concurrent_hits >= 1


def test_env_driven_temperature_live_cycle_runner_fetches_breakout_noaa_observations_concurrently() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    first_event = _maintenance_watch_event(now, "london:evt-breakout-noaa-1").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-noaa-1",
            ).resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    second_event = _maintenance_watch_event(now, "london:evt-breakout-noaa-2").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-noaa-2",
            ).resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGKK",
                }
            )
        }
    )
    wu_observation_by_event_id = {
        first_event.market_event_id: OfficialObservationSnapshot(
            observation_id="obs-breakout-noaa-concurrency-wu-1",
            source_name="wunderground.com",
            status="success",
            target_date=first_event.target_date,
            fetched_at=now,
            observed_high_c=Decimal("21"),
            observed_high_bucket_c=21,
            latest_observed_temp_c=Decimal("21"),
            latest_observed_bucket_c=21,
            new_high_detected=False,
            new_high_at=None,
        ),
        second_event.market_event_id: OfficialObservationSnapshot(
            observation_id="obs-breakout-noaa-concurrency-wu-2",
            source_name="wunderground.com",
            status="success",
            target_date=second_event.target_date,
            fetched_at=now,
            observed_high_c=Decimal("21"),
            observed_high_bucket_c=21,
            latest_observed_temp_c=Decimal("21"),
            latest_observed_bucket_c=21,
            new_high_detected=False,
            new_high_at=None,
        ),
    }
    noaa_signal_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    noaa_observation_service = _ConcurrentBreakoutNoaaObservationService(
        observation_by_station_id={
            "EGLL": OfficialObservationSnapshot(
                observation_id="obs-breakout-noaa-concurrency-1",
                source_name="weather.gov",
                status="success",
                target_date=first_event.target_date,
                fetched_at=now,
                observed_high_c=Decimal("22"),
                observed_high_bucket_c=22,
                latest_observed_temp_c=Decimal("22"),
                latest_observed_bucket_c=22,
                prior_observed_high_bucket_c=21,
                new_high_detected=True,
                new_high_at=noaa_signal_at,
            ),
            "EGKK": OfficialObservationSnapshot(
                observation_id="obs-breakout-noaa-concurrency-2",
                source_name="weather.gov",
                status="success",
                target_date=second_event.target_date,
                fetched_at=now,
                observed_high_c=Decimal("22"),
                observed_high_bucket_c=22,
                latest_observed_temp_c=Decimal("22"),
                latest_observed_bucket_c=22,
                prior_observed_high_bucket_c=21,
                new_high_detected=True,
                new_high_at=noaa_signal_at,
            ),
        }
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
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
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id=wu_observation_by_event_id
        ),
        forecast_service=forecast_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=first_event, city_profile=_city_profile()),
        SimpleNamespace(event=second_event, city_profile=_city_profile()),
    ]

    prepared_session = runner._prepare_breakout_session(started_at=now)

    assert prepared_session is not None
    assert len(prepared_session.cycle_inputs) == 2
    assert noaa_observation_service.concurrent_hits >= 1
    assert len(noaa_observation_service.calls) == 2


def test_env_driven_temperature_live_cycle_runner_reuses_breakout_watchlist_between_universe_refreshes() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-cached-watchlist").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-cached-watchlist",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-cached-watchlist",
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
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([event])
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
        automation_service=automation_service,
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id={event.market_event_id: observation}
        ),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_universe_refresh_seconds=60,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=_city_profile())]
    runner._last_breakout_universe_refresh_at = now - timedelta(seconds=30)
    runner._last_breakout_poll_at = now - timedelta(seconds=runner.config.breakout_poll_seconds)

    from pm_path_arb.app import temperature_live_daemon as live_daemon_module

    original_utc_now = live_daemon_module.utc_now
    live_daemon_module.utc_now = lambda: now
    try:
        runner.run_background_breakout_poll()
    finally:
        live_daemon_module.utc_now = original_utc_now

    assert automation_service.global_discovery_calls == 0
    assert len(session_service.calls) == 1
    assert session_service.calls[0]["cycle_inputs"][0].breakout_only is True


def test_env_driven_temperature_live_cycle_runner_refreshes_breakout_universe_even_when_poll_not_due() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-refresh-only").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-refresh-only",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([event])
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
        automation_service=automation_service,
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(observation_by_event_id={}),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=300,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_breakout_universe_refresh_at = now - timedelta(seconds=61)
    runner._last_breakout_poll_at = now - timedelta(seconds=10)

    from pm_path_arb.app import temperature_live_daemon as live_daemon_module

    original_utc_now = live_daemon_module.utc_now
    live_daemon_module.utc_now = lambda: now
    try:
        runner.run_background_breakout_poll()
    finally:
        live_daemon_module.utc_now = original_utc_now

    assert automation_service.global_discovery_calls == 1
    assert [watch.event.market_event_id for watch in runner._breakout_watch_inputs] == [
        event.market_event_id
    ]
    assert session_service.calls == []


def test_env_driven_temperature_live_cycle_runner_preserves_breakout_signal_state_when_watchlist_temporarily_empties() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-dedupe").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-dedupe",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-dedupe",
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
    automation_service = _FakeAutomationServiceWithLightBreakoutDiscovery([])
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
        automation_service=automation_service,
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id={event.market_event_id: observation}
        ),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=_city_profile())]
    runner._breakout_processed_signal_times = {
        f"{event.market_event_id}::new_high": signal_at
    }

    runner._refresh_breakout_watch_inputs(started_at=now)

    assert runner._breakout_watch_inputs == []
    assert runner._breakout_processed_signal_times == {
        f"{event.market_event_id}::new_high": signal_at
    }

    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=_city_profile())]

    prepared_session = runner._prepare_breakout_session(started_at=now)

    assert prepared_session is None


def test_env_driven_temperature_live_cycle_runner_does_not_advance_universe_refresh_on_failure() -> None:
    previous_refresh_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-refresh-failure")
    automation_service = _FailingBreakoutDiscoveryAutomationService()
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
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=_city_profile())]
    runner._last_breakout_universe_refresh_at = previous_refresh_at

    runner._refresh_breakout_watch_inputs(started_at=now)

    assert automation_service.breakout_discovery_calls == 1
    assert runner._last_breakout_universe_refresh_at == previous_refresh_at
    assert [watch.event.market_event_id for watch in runner._breakout_watch_inputs] == [
        event.market_event_id
    ]


def test_env_driven_temperature_live_cycle_runner_prefers_light_breakout_discovery_when_available() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-light-discovery").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-light-discovery",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-light-discovery",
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
    automation_service = _FakeAutomationServiceWithLightBreakoutDiscovery([event])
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
        automation_service=automation_service,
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

    from pm_path_arb.app import temperature_live_daemon as live_daemon_module

    original_utc_now = live_daemon_module.utc_now
    live_daemon_module.utc_now = lambda: now
    try:
        runner.run_background_breakout_poll()
    finally:
        live_daemon_module.utc_now = original_utc_now

    assert automation_service.breakout_discovery_calls == 1
    assert automation_service.global_discovery_calls == 0
    assert len(session_service.calls) == 1
    assert session_service.calls[0]["cycle_inputs"][0].breakout_only is True


def test_env_driven_temperature_live_cycle_runner_skips_background_breakout_during_global_scan() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([event])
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
        automation_service=automation_service,
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(observation_by_event_id={}),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._global_scan_inflight = True

    from pm_path_arb.app import temperature_live_daemon as live_daemon_module

    original_utc_now = live_daemon_module.utc_now
    live_daemon_module.utc_now = lambda: now
    try:
        runner.run_background_breakout_poll()
    finally:
        live_daemon_module.utc_now = original_utc_now

    assert automation_service.global_discovery_calls == 0
    assert session_service.calls == []
    assert runner._last_breakout_poll_at is None


def test_env_driven_temperature_live_cycle_runner_blocks_background_breakout_during_global_discovery() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout")
    city_profile = _city_profile()
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-during-discovery",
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
    automation_service = _BlockingDiscoveryAutomationService()
    session_service = _FakeSplitForecastSessionService()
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
        automation_service=automation_service,
        forecast_cycle_builder=_FakeBreakoutForecastCycleBuilder(
            observation_by_event_id={event.market_event_id: observation}
        ),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]
    reports: list[TemperatureLiveCycleReport] = []

    def _run_forecast_cycle() -> None:
        reports.append(runner._run_forecast_cycle(cycle_number=1, started_at=now))

    forecast_thread = threading.Thread(target=_run_forecast_cycle)
    forecast_thread.start()
    assert automation_service.entered.wait(timeout=2)

    from pm_path_arb.app import temperature_live_daemon as live_daemon_module

    original_utc_now = live_daemon_module.utc_now
    live_daemon_module.utc_now = lambda: now
    try:
        runner.run_background_breakout_poll()
    finally:
        live_daemon_module.utc_now = original_utc_now

    assert session_service.calls == []

    automation_service.release.set()
    forecast_thread.join(timeout=2)

    assert len(reports) == 1
    assert reports[0].discovery_mode == "global_scan"


def test_env_driven_temperature_live_cycle_runner_ignores_pullback_only_observations() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-pullback-ignored")
    city_profile = _city_profile()
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-pullback-ignored",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("21"),
        latest_observed_bucket_c=21,
        prior_observed_high_bucket_c=21,
        first_pullback_seen=True,
        first_pullback_at=datetime(2026, 4, 4, 15, 30, 0, tzinfo=UTC),
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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

    runner._run_breakout_cycle(cycle_number=3, started_at=now)

    assert stack.forecast_cycle_builder.calls[0]["official_observation_only"] is True
    assert session_service.calls == []
    assert runner._breakout_processed_signal_times == {}


def test_env_driven_temperature_live_cycle_runner_limits_breakout_orderbook_refresh_to_target_no_buckets() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _multi_bucket_breakout_event(now, "london:evt-breakout-targeted-books")
    city_profile = _city_profile()
    new_high_at = datetime(2026, 4, 4, 14, 0, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-targeted-books",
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
    )
    session_service = _FakeMaintenanceSessionService()
    orderbook_cache = _FakeOrderBookCache(
        {
            "token-20-no": (Decimal("0.97"), Decimal("0.98")),
            "token-21-no": (Decimal("0.95"), Decimal("0.96")),
            "token-23-no": (Decimal("0.93"), Decimal("0.94")),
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
    runner._orderbook_cache = orderbook_cache
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    runner._run_breakout_cycle(cycle_number=4, started_at=now)

    assert orderbook_cache.prefetch_calls == [
        {
            "token_ids": ["token-20-no", "token-21-no"],
            "refresh": True,
            "allow_individual_fallback": False,
        }
    ]
    assert orderbook_cache.get_calls == ["token-20-no", "token-21-no"]
    cycle_event = session_service.calls[0]["cycle_inputs"][0].event
    buckets_by_no_token_id = {
        bucket.no_token_id: bucket
        for bucket in cycle_event.buckets
        if bucket.no_token_id is not None
    }
    assert buckets_by_no_token_id["token-20-no"].no_best_ask == Decimal("0.98")
    assert buckets_by_no_token_id["token-21-no"].no_best_ask == Decimal("0.96")
    assert buckets_by_no_token_id["token-23-no"].no_best_ask == Decimal("0.90")
    assert buckets_by_no_token_id["token-22-no"].no_best_ask == Decimal("0.90")


def test_env_driven_temperature_live_cycle_runner_collect_breakout_signals_ignores_pullback() -> None:
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-signals-ignore-pullback",
        source_name="wunderground.com",
        status="success",
        target_date=date(2026, 4, 4),
        fetched_at=datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC),
        new_high_detected=True,
        new_high_at=signal_at,
        first_pullback_seen=True,
        first_pullback_at=datetime(2026, 4, 4, 15, 30, 0, tzinfo=UTC),
    )

    signals = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="london",
        timezone_name="Europe/London",
    )

    assert signals == {"new_high": signal_at}


def test_env_driven_temperature_live_cycle_runner_uses_breakout_ws_top_two_no_quotes() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _multi_bucket_breakout_event(now, "london:evt-breakout-ws-top-two")
    city_profile = _city_profile()
    new_high_at = datetime(2026, 4, 4, 14, 0, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-ws-top-two",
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
    )
    breakout_ws = _FakeBreakoutOrderBookWs(
        poll_batches=[
            [
                {
                    "event_type": "book",
                    "asset_id": "token-20-no",
                    "market": "market-token-20-no",
                    "timestamp": "1712244900000",
                    "bids": [
                        {"price": "0.95", "size": "11"},
                        {"price": "0.94", "size": "8"},
                    ],
                    "asks": [
                        {"price": "0.97", "size": "4"},
                        {"price": "0.98", "size": "12"},
                    ],
                },
                {
                    "event_type": "book",
                    "asset_id": "token-21-no",
                    "market": "market-token-21-no",
                    "timestamp": "1712244900000",
                    "bids": [
                        {"price": "0.93", "size": "7"},
                        {"price": "0.92", "size": "10"},
                    ],
                    "asks": [
                        {"price": "0.96", "size": "5"},
                        {"price": "0.99", "size": "15"},
                    ],
                },
            ]
        ]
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
        breakout_orderbook_ws=breakout_ws,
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
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    runner._run_breakout_cycle(cycle_number=4, started_at=now)

    assert breakout_ws.connect_calls == 1
    assert breakout_ws.subscribe_calls == [[
        "token-20-no",
        "token-21-no",
        "token-22-no",
        "token-23-no",
    ]]
    cycle_event = session_service.calls[0]["cycle_inputs"][0].event
    buckets_by_no_token_id = {
        bucket.no_token_id: bucket
        for bucket in cycle_event.buckets
        if bucket.no_token_id is not None
    }
    assert buckets_by_no_token_id["token-20-no"].no_best_ask == Decimal("0.97")
    assert [level.price for level in buckets_by_no_token_id["token-20-no"].no_ask_levels] == [
        Decimal("0.97"),
        Decimal("0.98"),
    ]
    assert [level.price for level in buckets_by_no_token_id["token-21-no"].no_bid_levels] == [
        Decimal("0.93"),
        Decimal("0.92"),
    ]


def test_env_driven_temperature_live_cycle_runner_uses_only_fresh_breakout_cached_orderbooks_when_batch_refresh_fails() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _multi_bucket_breakout_event(now, "london:evt-breakout-books-fresh-cache")
    city_profile = _city_profile()
    new_high_at = datetime(2026, 4, 4, 14, 0, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-books-fresh-cache",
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
    )
    session_service = _FakeMaintenanceSessionService()
    orderbook_cache = _FakeOrderBookCache(
        {
            "token-20-no": (Decimal("0.97"), Decimal("0.98")),
            "token-21-no": (Decimal("0.95"), Decimal("0.96")),
        },
        stale_tokens={"token-21-no"},
        prefetch_error=RuntimeError("books_endpoint_timeout"),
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
    runner._breakout_orderbook_cache = orderbook_cache
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    runner._run_breakout_cycle(cycle_number=4, started_at=now)

    assert orderbook_cache.prefetch_calls == [
        {
            "token_ids": ["token-20-no", "token-21-no"],
            "refresh": True,
            "allow_individual_fallback": False,
        }
    ]
    assert orderbook_cache.stale_checks == [
        {"token_id": "token-20-no", "max_age_ms": 1500},
        {"token_id": "token-21-no", "max_age_ms": 1500},
    ]
    assert orderbook_cache.get_calls == ["token-20-no"]
    cycle_event = session_service.calls[0]["cycle_inputs"][0].event
    buckets_by_no_token_id = {
        bucket.no_token_id: bucket
        for bucket in cycle_event.buckets
        if bucket.no_token_id is not None
    }
    assert buckets_by_no_token_id["token-20-no"].no_best_ask == Decimal("0.98")
    assert buckets_by_no_token_id["token-21-no"].no_best_bid is None
    assert buckets_by_no_token_id["token-21-no"].no_best_ask is None


def test_env_driven_temperature_live_cycle_runner_falls_back_to_primary_cache_when_breakout_cache_has_no_fresh_quotes() -> None:
    now = datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC)
    event = _multi_bucket_breakout_event(now, "london:evt-breakout-books-primary-fallback")
    city_profile = _city_profile()
    new_high_at = datetime(2026, 4, 4, 14, 0, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-books-primary-fallback",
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
    )
    session_service = _FakeMaintenanceSessionService()
    breakout_orderbook_cache = _FakeOrderBookCache(
        {
            "token-20-no": (Decimal("0.97"), Decimal("0.98")),
            "token-21-no": (Decimal("0.95"), Decimal("0.96")),
        },
        stale_tokens={"token-20-no", "token-21-no"},
        prefetch_error=RuntimeError("books_endpoint_timeout"),
    )
    primary_orderbook_cache = _FakeOrderBookCache(
        {
            "token-20-no": (Decimal("0.87"), Decimal("0.88")),
            "token-21-no": (Decimal("0.85"), Decimal("0.86")),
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
    runner._breakout_orderbook_cache = breakout_orderbook_cache
    runner._orderbook_cache = primary_orderbook_cache
    runner._breakout_watch_inputs = [SimpleNamespace(event=event, city_profile=city_profile)]

    runner._run_breakout_cycle(cycle_number=4, started_at=now)

    assert breakout_orderbook_cache.prefetch_calls == [
        {
            "token_ids": ["token-20-no", "token-21-no"],
            "refresh": True,
            "allow_individual_fallback": False,
        }
    ]
    assert breakout_orderbook_cache.get_calls == []
    assert primary_orderbook_cache.get_calls == ["token-20-no", "token-21-no"]
    cycle_event = session_service.calls[0]["cycle_inputs"][0].event
    buckets_by_no_token_id = {
        bucket.no_token_id: bucket
        for bucket in cycle_event.buckets
        if bucket.no_token_id is not None
    }
    assert buckets_by_no_token_id["token-20-no"].no_best_ask == Decimal("0.88")
    assert buckets_by_no_token_id["token-21-no"].no_best_ask == Decimal("0.86")


def test_env_driven_temperature_live_cycle_runner_collect_breakout_signals_respects_breakout_toggle() -> None:
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-toggle",
        source_name="wunderground.com",
        status="success",
        target_date=date(2026, 4, 4),
        fetched_at=datetime(2026, 4, 4, 15, 35, 0, tzinfo=UTC),
        new_high_detected=True,
        new_high_at=signal_at,
        first_pullback_seen=True,
        first_pullback_at=datetime(2026, 4, 4, 15, 30, 0, tzinfo=UTC),
    )

    signals = EnvDrivenTemperatureLiveCycleRunner._collect_breakout_signals(
        observation=observation,
        city_key="london",
        timezone_name="Europe/London",
        breakout_enabled=False,
    )

    assert signals == {}


def test_env_driven_temperature_live_cycle_runner_prefers_fresher_breakout_signal_source() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-fresher-signal-source")
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    city_profile = _city_profile()
    wu_signal_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-fresher-source-wu",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        latest_observed_at=now - timedelta(minutes=1),
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=wu_signal_at,
    )
    noaa_signal_at = datetime(2026, 4, 4, 15, 3, 0, tzinfo=UTC)
    noaa_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-fresher-source-noaa",
        source_name="weather.gov",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        latest_observed_at=now - timedelta(minutes=4),
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=noaa_signal_at,
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(
        observation_by_station_id={"EGLL": noaa_observation}
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
            observation_by_event_id={event.market_event_id: wu_observation}
        ),
        forecast_service=forecast_service,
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
    submitted_cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert submitted_cycle_input.forecast_snapshot.official_observation is not None
    assert submitted_cycle_input.forecast_snapshot.official_observation.source_name == "wunderground.com"
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == wu_signal_at


def test_env_driven_temperature_live_cycle_runner_deduplicates_cross_source_breakout_signal_times() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout-cross-source-dedupe")
    event = event.model_copy(
        update={
            "resolution_source": event.resolution_source.model_copy(
                update={
                    "source_name": "wunderground.com",
                    "station_id": "EGLL",
                }
            )
        }
    )
    city_profile = _city_profile()
    wu_signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    noaa_signal_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    wu_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-cross-source-dedupe-wu-1",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        latest_observed_at=now - timedelta(minutes=1),
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=wu_signal_at,
    )
    wu_observation_after_flip = wu_observation.model_copy(
        update={
            "observation_id": "obs-breakout-cross-source-dedupe-wu-2",
            "fetched_at": now + timedelta(minutes=1),
            "latest_observed_at": now - timedelta(minutes=15),
        }
    )
    noaa_observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-cross-source-dedupe-noaa",
        source_name="weather.gov",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        observed_high_c=Decimal("22"),
        observed_high_bucket_c=22,
        latest_observed_temp_c=Decimal("22"),
        latest_observed_bucket_c=22,
        latest_observed_at=now - timedelta(minutes=4),
        prior_observed_high_bucket_c=21,
        new_high_detected=True,
        new_high_at=noaa_signal_at,
    )
    forecast_cycle_builder = _FakeBreakoutForecastCycleBuilder(
        observation_by_event_id={event.market_event_id: wu_observation}
    )
    noaa_observation_service = _FakeBreakoutNoaaObservationService(
        observation_by_station_id={"EGLL": noaa_observation}
    )
    forecast_service = _FakeBreakoutNoaaForecastService(
        observation_service=noaa_observation_service
    )
    session_service = _FakeBreakoutExecutionSessionService(submit_entry=True)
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
        forecast_cycle_builder=forecast_cycle_builder,
        forecast_service=forecast_service,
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
    first_cycle_input = session_service.calls[0]["cycle_inputs"][0]
    assert first_cycle_input.forecast_snapshot.official_observation is not None
    assert first_cycle_input.forecast_snapshot.official_observation.source_name == "wunderground.com"
    assert runner._breakout_processed_signal_times[f"{event.market_event_id}::new_high"] == noaa_signal_at

    forecast_cycle_builder._observation_by_event_id[event.market_event_id] = wu_observation_after_flip

    runner._run_breakout_cycle(cycle_number=3, started_at=now + timedelta(minutes=1))

    assert len(session_service.calls) == 1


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


def test_env_driven_temperature_live_cycle_runner_uses_breakout_poll_interval_outside_maintenance() -> None:
    now = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    same_day_wu = _maintenance_watch_event(now, "london:evt-breakout").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([same_day_wu])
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
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=300,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=same_day_wu, city_profile=_city_profile())
    ]
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._last_breakout_universe_refresh_at = now
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)

    assert runner.planned_discovery_mode(now) == "breakout_poll"
    assert runner.next_wait_seconds(now) == 60


def test_env_driven_temperature_live_cycle_runner_can_disable_main_loop_breakout_polling() -> None:
    now = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    same_day_wu = _maintenance_watch_event(now, "london:evt-breakout-disabled").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-disabled",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([same_day_wu])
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
        automation_service=automation_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=5,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=same_day_wu, city_profile=_city_profile())
    ]
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._last_breakout_universe_refresh_at = now
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 3, 56, tzinfo=UTC)
    runner.set_main_loop_breakout_poll_enabled(False)

    assert runner.planned_discovery_mode(now) == "global_scan"
    assert runner.next_wait_seconds(now) == 360


def test_env_driven_temperature_live_cycle_runner_preserves_five_second_breakout_poll_interval() -> None:
    now = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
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
                    t1_seconds=5,
                    min_quote_lifetime_seconds=5,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithGlobalBreakoutDiscovery([same_day_wu]),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=5,
            polymarket_temperature_breakout_universe_refresh_seconds=60,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=same_day_wu, city_profile=_city_profile())
    ]
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._last_breakout_universe_refresh_at = now
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 3, 56, tzinfo=UTC)

    assert runner.config.breakout_poll_seconds == 5
    assert runner.planned_discovery_mode(now) == "breakout_poll"
    assert runner.next_wait_seconds(now) == 1


def test_env_driven_temperature_live_cycle_runner_uses_universe_refresh_interval_when_breakout_watchlist_empty() -> None:
    now = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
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
                    t1_seconds=5,
                    min_quote_lifetime_seconds=5,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithGlobalBreakoutDiscovery([same_day_wu]),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=5,
            polymarket_temperature_breakout_universe_refresh_seconds=60,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = []
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._last_breakout_universe_refresh_at = datetime(2026, 4, 4, 15, 3, 35, tzinfo=UTC)
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 3, 59, tzinfo=UTC)

    assert runner.planned_discovery_mode(now) == "breakout_poll"
    assert runner.next_wait_seconds(now) == 35


def test_env_driven_temperature_live_cycle_runner_uses_configured_universe_refresh_interval() -> None:
    now = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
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
                    t1_seconds=5,
                    min_quote_lifetime_seconds=5,
                    buy_yes=False,
                    buy_no=True,
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithGlobalBreakoutDiscovery([same_day_wu]),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(
            polymarket_automation_enabled=True,
            polymarket_temperature_breakout_poll_seconds=5,
            polymarket_temperature_breakout_universe_refresh_seconds=10,
        ),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._breakout_watch_inputs = []
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._last_breakout_universe_refresh_at = datetime(2026, 4, 4, 15, 3, 53, tzinfo=UTC)
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 3, 59, tzinfo=UTC)

    assert runner.config.breakout_universe_refresh_seconds == 10
    assert runner.planned_discovery_mode(now) == "breakout_poll"
    assert runner.next_wait_seconds(now) == 3


def test_env_driven_temperature_live_cycle_runner_refreshes_breakout_universe_before_polling() -> None:
    now = datetime(2026, 4, 4, 15, 5, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-breakout").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout",
            ).resolution_source.model_copy(update={"source_name": "wunderground.com"})
        }
    )
    signal_at = datetime(2026, 4, 4, 15, 2, 0, tzinfo=UTC)
    observation = OfficialObservationSnapshot(
        observation_id="obs-breakout-refresh",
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
    automation_service = _FakeAutomationServiceWithGlobalBreakoutDiscovery([event])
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
        automation_service=automation_service,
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

    report = runner._run_breakout_poll_only_cycle(cycle_number=2, started_at=now)

    assert report.discovery_mode == "breakout_poll"
    assert automation_service.global_discovery_calls == 1
    assert [watch.event.market_event_id for watch in runner._breakout_watch_inputs] == [
        event.market_event_id
    ]
    assert len(session_service.calls) == 1
    assert session_service.calls[0]["cycle_inputs"][0].breakout_only is True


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


def test_env_driven_temperature_live_cycle_runner_runs_global_scan_immediately_after_crossing_cycle_boundary_with_breakout_support() -> None:
    now = datetime(2026, 4, 4, 15, 10, 5, tzinfo=UTC)
    same_day_wu = _maintenance_watch_event(now, "london:evt-breakout-boundary").model_copy(
        update={
            "resolution_source": _maintenance_watch_event(
                now,
                "london:evt-breakout-boundary",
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
                )
            }
        ),
        automation_service=_FakeAutomationServiceWithGlobalBreakoutDiscovery([same_day_wu]),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._last_forecast_cycle_at = datetime(2026, 4, 4, 15, 0, 0, tzinfo=UTC)
    runner._breakout_watch_inputs = [
        SimpleNamespace(event=same_day_wu, city_profile=_city_profile())
    ]
    runner._last_breakout_universe_refresh_at = datetime(2026, 4, 4, 15, 4, 0, tzinfo=UTC)
    runner._last_breakout_poll_at = datetime(2026, 4, 4, 15, 9, 59, tzinfo=UTC)

    assert runner.planned_discovery_mode(now) == "global_scan"
    assert runner.next_wait_seconds(now) == 0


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


def test_env_driven_temperature_live_cycle_runner_carries_forward_same_day_anchor_states(monkeypatch) -> None:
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
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    monkeypatch.setattr("pm_path_arb.app.temperature_live_daemon.utc_now", lambda: now)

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


def test_env_driven_temperature_live_cycle_runner_uses_discovery_events_for_initial_source_exposure() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-source-slot")
    token_id = event.buckets[0].no_token_id or event.buckets[0].token_id
    city_profile = _city_profile()

    class _SplitDiscoveryAutomationService:
        def discover_once(self, **kwargs) -> TemperaturePaperDiscoveryResult:
            del kwargs
            return TemperaturePaperDiscoveryResult(
                city_results=[
                    TemperatureAutomationCityResult(
                        requested_name=city_profile.requested_name or city_profile.display_name,
                        status="resolved",
                        city_profile=city_profile,
                    )
                ],
                cities_by_key={city_profile.city_key: city_profile},
                catalog_snapshots=[
                    CatalogSnapshot(
                        city_key=city_profile.city_key,
                        eligible_events=[event],
                    )
                ],
                eligible_events=[event],
            )

    class _CapturingSplitSessionService:
        def __init__(self) -> None:
            self.timeline_calls = []

        def build_forecast_t1_steps(self, **kwargs):
            return [SimpleNamespace(at=kwargs["now"], cycle_inputs=[])]

        def run_timeline(self, **kwargs) -> TemperaturePaperSessionResult:
            self.timeline_calls.append(kwargs)
            step_at = kwargs["steps"][0].at
            return TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=[city_profile.city_key],
                    started_at=step_at,
                    updated_at=step_at,
                ),
                batch_result=TemperaturePaperBatchResult(
                    outputs=[],
                    ledger=kwargs["initial_ledger"].model_copy(deep=True),
                    exposure=kwargs["initial_exposure"].model_copy(deep=True),
                ),
            )

    observed = ObservedPortfolioState(
        position_sizes_by_token={token_id: Decimal("10")},
        generated_at=now,
    )
    ledger_override = PaperExecutionLedger(
        positions={
            token_id: PositionThesis(
                position_id=f"pos:{token_id}",
                token_id=token_id,
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-1",
                latest_distribution_id="dist-1",
                entry_price=Decimal("0.80"),
                current_price=Decimal("0.80"),
                open_size=Decimal("10"),
                breakout_open_size=Decimal("10"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    session_service = _CapturingSplitSessionService()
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
        automation_service=_SplitDiscoveryAutomationService(),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(
            observed=observed,
            ledger_override=ledger_override,
        ),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert len(session_service.timeline_calls) == 1
    initial_exposure = session_service.timeline_calls[0]["initial_exposure"]
    assert initial_exposure.open_position_size(token_id) == Decimal("10")
    assert initial_exposure.breakout_open_position_size(token_id) == Decimal("10")
    assert initial_exposure.ordinary_open_position_size(token_id) == Decimal("0")


def test_env_driven_temperature_live_cycle_runner_overlays_live_no_quotes_for_split_forecast_steps() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-orderbook-overlay")
    city_profile = _city_profile()
    base_cycle_input = _maintenance_cycle_input(now).model_copy(update={"event": event})

    class _SplitDiscoveryAutomationService:
        def discover_once(self, **kwargs) -> TemperaturePaperDiscoveryResult:
            del kwargs
            return TemperaturePaperDiscoveryResult(
                city_results=[
                    TemperatureAutomationCityResult(
                        requested_name=city_profile.requested_name or city_profile.display_name,
                        status="resolved",
                        city_profile=city_profile,
                    )
                ],
                cities_by_key={city_profile.city_key: city_profile},
                catalog_snapshots=[
                    CatalogSnapshot(
                        city_key=city_profile.city_key,
                        eligible_events=[event],
                    )
                ],
                eligible_events=[event],
            )

    class _CapturingSplitSessionService:
        def __init__(self) -> None:
            self.timeline_calls = []

        def build_forecast_t1_steps(self, **kwargs):
            return [SimpleNamespace(at=kwargs["now"], cycle_inputs=[base_cycle_input])]

        def run_timeline(self, **kwargs) -> TemperaturePaperSessionResult:
            self.timeline_calls.append(kwargs)
            step_at = kwargs["steps"][0].at
            return TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=[city_profile.city_key],
                    started_at=step_at,
                    updated_at=step_at,
                ),
                batch_result=TemperaturePaperBatchResult(
                    outputs=[],
                    ledger=kwargs["initial_ledger"].model_copy(deep=True),
                    exposure=kwargs["initial_exposure"].model_copy(deep=True),
                ),
            )

    session_service = _CapturingSplitSessionService()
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
        automation_service=_SplitDiscoveryAutomationService(),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    orderbook_cache = _FakeOrderBookCache(
        {
            "token-1": (Decimal("0.33"), Decimal("0.37")),
            "token-1-no": (Decimal("0.62"), Decimal("0.66")),
        }
    )
    runner._orderbook_cache = orderbook_cache

    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert len(session_service.timeline_calls) == 1
    step_cycle_input = session_service.timeline_calls[0]["steps"][0].cycle_inputs[0]
    bucket = step_cycle_input.event.buckets[0]
    assert bucket.best_bid == Decimal("0.20")
    assert bucket.best_ask == Decimal("0.24")
    assert bucket.no_best_bid == Decimal("0.62")
    assert bucket.no_best_ask == Decimal("0.66")
    assert orderbook_cache.prefetch_calls == [
        {
            "token_ids": ["token-1-no"],
            "refresh": True,
            "allow_individual_fallback": True,
        }
    ]
    assert orderbook_cache.get_calls == ["token-1-no"]


def test_env_driven_temperature_live_cycle_runner_overlays_live_fee_rate_for_no_books() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-orderbook-fee-rate")
    cycle_input = _maintenance_cycle_input(now).model_copy(update={"event": event})
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    orderbook_cache = _FakeOrderBookCache(
        {
            "token-1-no": (Decimal("0.62"), Decimal("0.66")),
        },
        fee_rates_by_token_id={"token-1-no": Decimal("500")},
    )
    runner._orderbook_cache = orderbook_cache

    refreshed_inputs = runner._overlay_live_no_orderbooks([cycle_input])

    assert refreshed_inputs[0].fee_rate_bps == Decimal("500")
    assert orderbook_cache.fee_rate_calls == ["token-1-no"]


def test_env_driven_temperature_live_cycle_runner_overlays_live_yes_orderbook_depth() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    cycle_input = _maintenance_cycle_input(now)
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    orderbook_cache = _FakeOrderBookCache(
        {
            "token-1": (Decimal("0.33"), Decimal("0.37")),
            "token-1-no": (Decimal("0.62"), Decimal("0.66")),
        },
        levels_by_token_id={
            "token-1": {
                "bids": [
                    (Decimal("0.01"), Decimal("5")),
                    (Decimal("0.33"), Decimal("30")),
                    (Decimal("0.32"), Decimal("18")),
                ],
                "asks": [
                    (Decimal("0.99"), Decimal("7")),
                    (Decimal("0.37"), Decimal("20")),
                    (Decimal("0.38"), Decimal("11")),
                ],
            },
            "token-1-no": {
                "bids": [
                    (Decimal("0.02"), Decimal("6")),
                    (Decimal("0.62"), Decimal("12")),
                    (Decimal("0.61"), Decimal("8")),
                ],
                "asks": [
                    (Decimal("0.98"), Decimal("4")),
                    (Decimal("0.66"), Decimal("9")),
                    (Decimal("0.67"), Decimal("3")),
                ],
            },
        },
        fee_rates_by_token_id={
            "token-1": Decimal("500"),
            "token-1-no": Decimal("500"),
        },
    )
    runner._orderbook_cache = orderbook_cache

    refreshed_inputs = runner._overlay_live_orderbooks([cycle_input])

    bucket = refreshed_inputs[0].event.buckets[0]
    assert bucket.best_bid == Decimal("0.33")
    assert bucket.best_ask == Decimal("0.37")
    assert bucket.bid_levels == (
        PriceLevel(price=Decimal("0.33"), quantity=Decimal("30")),
        PriceLevel(price=Decimal("0.32"), quantity=Decimal("18")),
    )
    assert bucket.ask_levels == (
        PriceLevel(price=Decimal("0.37"), quantity=Decimal("20")),
        PriceLevel(price=Decimal("0.38"), quantity=Decimal("11")),
    )
    assert bucket.no_best_bid == Decimal("0.62")
    assert bucket.no_best_ask == Decimal("0.66")
    assert bucket.no_bid_levels == (
        PriceLevel(price=Decimal("0.62"), quantity=Decimal("12")),
        PriceLevel(price=Decimal("0.61"), quantity=Decimal("8")),
    )
    assert bucket.no_ask_levels == (
        PriceLevel(price=Decimal("0.66"), quantity=Decimal("9")),
        PriceLevel(price=Decimal("0.67"), quantity=Decimal("3")),
    )


def test_env_driven_temperature_live_cycle_runner_orders_pre_breakout_no_ask_depth() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    cycle_input = _maintenance_cycle_input(now)
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    orderbook_cache = _FakeOrderBookCache(
        {
            "token-1": (Decimal("0.20"), Decimal("0.21")),
            "token-1-no": (Decimal("0.68"), Decimal("0.70")),
        },
        levels_by_token_id={
            "token-1": {
                "bids": [(Decimal("0.20"), Decimal("5"))],
                "asks": [(Decimal("0.21"), Decimal("5"))],
            },
            "token-1-no": {
                "bids": [(Decimal("0.68"), Decimal("7"))],
                "asks": [
                    (Decimal("0.99"), Decimal("105")),
                    (Decimal("0.98"), Decimal("95.43")),
                    (Decimal("0.70"), Decimal("5")),
                    (Decimal("0.71"), Decimal("9")),
                ],
            },
        },
    )
    runner._orderbook_cache = orderbook_cache

    refreshed_inputs = runner._overlay_live_orderbooks([cycle_input])

    bucket = refreshed_inputs[0].event.buckets[0]
    assert bucket.no_best_ask == Decimal("0.70")
    assert bucket.no_ask_levels == (
        PriceLevel(price=Decimal("0.70"), quantity=Decimal("5")),
        PriceLevel(price=Decimal("0.71"), quantity=Decimal("9")),
    )


def test_env_driven_temperature_live_cycle_runner_clears_split_forecast_no_quotes_when_live_book_missing() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-orderbook-overlay-missing-no")
    city_profile = _city_profile()
    base_cycle_input = _maintenance_cycle_input(now).model_copy(update={"event": event})

    class _SplitDiscoveryAutomationService:
        def discover_once(self, **kwargs) -> TemperaturePaperDiscoveryResult:
            del kwargs
            return TemperaturePaperDiscoveryResult(
                city_results=[
                    TemperatureAutomationCityResult(
                        requested_name=city_profile.requested_name or city_profile.display_name,
                        status="resolved",
                        city_profile=city_profile,
                    )
                ],
                cities_by_key={city_profile.city_key: city_profile},
                catalog_snapshots=[
                    CatalogSnapshot(
                        city_key=city_profile.city_key,
                        eligible_events=[event],
                    )
                ],
                eligible_events=[event],
            )

    class _CapturingSplitSessionService:
        def __init__(self) -> None:
            self.timeline_calls = []

        def build_forecast_t1_steps(self, **kwargs):
            return [SimpleNamespace(at=kwargs["now"], cycle_inputs=[base_cycle_input])]

        def run_timeline(self, **kwargs) -> TemperaturePaperSessionResult:
            self.timeline_calls.append(kwargs)
            step_at = kwargs["steps"][0].at
            return TemperaturePaperSessionResult(
                run=TemperatureRun(
                    run_id=kwargs["run_id"],
                    mode=TemperatureRuntimeMode.LIVE,
                    active_city_keys=[city_profile.city_key],
                    started_at=step_at,
                    updated_at=step_at,
                ),
                batch_result=TemperaturePaperBatchResult(
                    outputs=[],
                    ledger=kwargs["initial_ledger"].model_copy(deep=True),
                    exposure=kwargs["initial_exposure"].model_copy(deep=True),
                ),
            )

    session_service = _CapturingSplitSessionService()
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
        automation_service=_SplitDiscoveryAutomationService(),
        session_service=session_service,
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_service=_FakeSettlementService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )

    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    runner._orderbook_cache = _FakeOrderBookCache({})

    runner._run_forecast_cycle(cycle_number=1, started_at=now)

    assert len(session_service.timeline_calls) == 1
    step_cycle_input = session_service.timeline_calls[0]["steps"][0].cycle_inputs[0]
    bucket = step_cycle_input.event.buckets[0]
    assert bucket.best_bid == Decimal("0.20")
    assert bucket.best_ask == Decimal("0.24")
    assert bucket.no_best_bid is None
    assert bucket.no_best_ask is None


def test_env_driven_temperature_live_cycle_runner_does_not_fetch_missing_no_books_after_prefetch() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    event = _maintenance_watch_event(now, "london:evt-orderbook-overlay-missing-no-no-fetch")
    cycle_input = _maintenance_cycle_input(now).model_copy(update={"event": event})

    class _MissingAfterPrefetchCache:
        def __init__(self) -> None:
            self.prefetch_calls = []
            self.get_called = False

        def prefetch(
            self,
            token_ids,
            *,
            refresh: bool = False,
            allow_individual_fallback: bool = True,
        ) -> None:
            self.prefetch_calls.append(
                {
                    "token_ids": list(token_ids),
                    "refresh": refresh,
                    "allow_individual_fallback": allow_individual_fallback,
                }
            )

        def get_cached(self, token_id: str):
            raise KeyError(token_id)

        def get(self, token_id: str, *, refresh: bool = False):
            del token_id, refresh
            self.get_called = True
            raise AssertionError("missing prefetched orderbooks must not use single-token fallback")

    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        live_reconciliation_service=_FakeLiveReconciliationService(),
        settlement_feedback_service=TemperatureSettlementFeedbackService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_automation_enabled=True),
    )
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stack=stack)
    orderbook_cache = _MissingAfterPrefetchCache()
    runner._orderbook_cache = orderbook_cache

    refreshed_inputs = runner._overlay_live_no_orderbooks([cycle_input])

    bucket = refreshed_inputs[0].event.buckets[0]
    assert bucket.no_best_bid is None
    assert bucket.no_best_ask is None
    assert bucket.no_bid_levels == ()
    assert bucket.no_ask_levels == ()
    assert not orderbook_cache.get_called
    assert orderbook_cache.prefetch_calls == [
        {
            "token_ids": ["token-1-no"],
            "refresh": True,
            "allow_individual_fallback": True,
        }
    ]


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
