from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pm_path_arb.temperature.backtest import (
    TemperatureBacktestInput,
    TemperatureBacktestSimulator,
    TemperatureBacktestStep,
)
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.models.system import CycleSummaryRecord, PricingSnapshot, TemperatureRun
from pm_path_arb.temperature.orchestration.cycle import TemperatureEntryCycleResult
from pm_path_arb.temperature.orchestration import TemperaturePaperCycleInput
from pm_path_arb.temperature.risk import RiskEvaluationBatch
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureAlphaStatus,
    TemperatureBucketShape,
    TemperatureMetric,
    TemperatureMarketState,
    TemperatureRunState,
    TemperatureRuntimeMode,
)


def _event() -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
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
                condition_id="condition-1",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.49"),
                best_ask=Decimal("0.51"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )


def _forecast_snapshot() -> ForecastSnapshot:
    now = datetime.now(UTC)
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-1",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("21"),
            )
        ],
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )


def _distribution() -> TemperatureDistribution:
    return TemperatureDistribution(
        distribution_id="dist-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={21: Decimal("1.0")},
        support_min_c=21,
        support_max_c=21,
        generated_at=datetime.now(UTC),
    )


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.BACKTEST),
    )


def _global_scan_strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=[]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.BACKTEST),
    )


class _RecordingBacktestRuntime:
    def __init__(self) -> None:
        self.seen_kwargs: list[dict] = []

    def start(self, *, active_city_keys, now, run_id=None):
        return (
            TemperatureRun(
                run_id=run_id or "backtest-recording-runtime",
                mode=TemperatureRuntimeMode.BACKTEST,
                status=TemperatureRunState.READY,
                active_city_keys=list(active_city_keys),
                started_at=now,
                updated_at=now,
            ),
            [],
        )

    def run_entry_cycle(self, **kwargs):
        self.seen_kwargs.append(kwargs)
        event = kwargs["event"]
        distribution = kwargs["distribution"]
        forecast_snapshot = kwargs["forecast_snapshot"]
        now = kwargs["now"]
        run = kwargs["run"]
        return (
            TemperatureEntryCycleResult(risk_batch=RiskEvaluationBatch()),
            PricingSnapshot(
                snapshot_id=f"pricing:{event.market_event_id}",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                distribution_id=distribution.distribution_id,
                fair_values=[],
                created_at=now,
            ),
            CycleSummaryRecord(
                summary_id=f"summary:{event.market_event_id}",
                run_id=run.run_id,
                mode=TemperatureRuntimeMode.BACKTEST,
                city_key=event.city_key,
                target_date=event.target_date,
                market_event_id=event.market_event_id,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                distribution_id=distribution.distribution_id,
                fair_value_count=0,
                candidate_count=0,
                risk_approved_count=0,
                intent_count=0,
                alpha_status=TemperatureAlphaStatus.DISABLED,
                created_at=now,
            ),
        )


def test_temperature_backtest_simulator_reports_positive_pnl_for_winning_bucket() -> None:
    result = TemperatureBacktestSimulator().run(
        strategy_config=_strategy_config(),
        backtest_input=TemperatureBacktestInput(
            cycles=[
                TemperaturePaperCycleInput(
                    event=_event(),
                    distribution=_distribution(),
                    forecast_snapshot=_forecast_snapshot(),
                )
            ],
            resolution_payouts_by_token={"token-1": Decimal("1.0")},
        ),
        now=datetime.now(UTC),
        run_id="backtest-1",
    )

    assert result.run.mode is TemperatureRuntimeMode.BACKTEST
    assert result.report.step_count == 1
    assert result.report.cycle_count == 1
    assert result.report.filled_entry_count == 0
    assert result.report.open_position_count == 0
    assert result.report.gross_entry_cost_usd == Decimal("0")
    assert result.report.settlement_value_usd == Decimal("0")
    assert result.report.net_pnl_usd == Decimal("0")


def test_temperature_backtest_carries_inventory_across_steps() -> None:
    now = datetime.now(UTC)
    result = TemperatureBacktestSimulator().run(
        strategy_config=_strategy_config(),
        backtest_input=TemperatureBacktestInput(
            steps=[
                TemperatureBacktestStep(
                    at=now,
                    cycles=[
                        TemperaturePaperCycleInput(
                            event=_event(),
                            distribution=_distribution(),
                            forecast_snapshot=_forecast_snapshot(),
                        )
                    ],
                ),
                TemperatureBacktestStep(
                    at=now + timedelta(hours=1),
                    cycles=[
                        TemperaturePaperCycleInput(
                            event=_event(),
                            distribution=_distribution(),
                            forecast_snapshot=_forecast_snapshot(),
                        )
                    ],
                ),
            ],
            resolution_payouts_by_token={"token-1": Decimal("1.0")},
        ),
        now=now,
        run_id="backtest-steps-1",
    )

    assert result.report.step_count == 2
    assert result.report.cycle_count == 2
    assert result.report.filled_entry_count == 0
    assert len(result.step_results) == 2
    assert result.step_results[1].outputs[0].cycle_result.risk_batch.rejected == []


def test_temperature_backtest_derives_active_city_keys_when_global_scan_config_is_empty() -> None:
    result = TemperatureBacktestSimulator().run(
        strategy_config=_global_scan_strategy_config(),
        backtest_input=TemperatureBacktestInput(
            cycles=[
                TemperaturePaperCycleInput(
                    event=_event(),
                    distribution=_distribution(),
                    forecast_snapshot=_forecast_snapshot(),
                )
            ],
            resolution_payouts_by_token={"token-1": Decimal("1.0")},
        ),
        now=datetime.now(UTC),
        run_id="backtest-global-scan-1",
    )

    assert result.run.active_city_keys == ["london"]


def test_temperature_backtest_passes_city_entry_hour_overrides_to_runtime() -> None:
    runtime = _RecordingBacktestRuntime()
    simulator = TemperatureBacktestSimulator(runtime=runtime)
    event = _event().model_copy(
        update={
            "city_key": "nyc",
            "display_name": "New York, New York, United States",
            "timezone": "America/New_York",
        }
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(
            target_cities=["nyc"],
            local_start_time=datetime(2026, 4, 1, 5, 0, tzinfo=UTC).time(),
            city_entry_hour_map={"new york": datetime(2026, 4, 1, 2, 0, tzinfo=UTC).time()},
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.BACKTEST),
    )

    simulator.run(
        strategy_config=strategy_config,
        backtest_input=TemperatureBacktestInput(
            cycles=[
                TemperaturePaperCycleInput(
                    event=event,
                    distribution=_distribution(),
                    forecast_snapshot=_forecast_snapshot(),
                )
            ],
            resolution_payouts_by_token={"token-1": Decimal("1.0")},
        ),
        now=datetime.now(UTC),
        run_id="backtest-city-gate",
    )

    assert len(runtime.seen_kwargs) == 1
    assert runtime.seen_kwargs[0]["same_day_buy_no_start_local_time"] == datetime(
        2026, 4, 1, 5, 0, tzinfo=UTC
    ).time()
    assert runtime.seen_kwargs[0]["same_day_buy_no_start_local_time_by_city"] == {
        "new york": datetime(2026, 4, 1, 2, 0, tzinfo=UTC).time()
    }
