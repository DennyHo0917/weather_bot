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
from pm_path_arb.temperature.orchestration import TemperaturePaperCycleInput
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureBucketShape,
    TemperatureMetric,
    TemperatureMarketState,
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
    assert result.report.filled_entry_count == 1
    assert result.report.open_position_count == 1
    assert result.report.gross_entry_cost_usd.quantize(Decimal("0.01")) == Decimal("20.00")
    assert result.report.settlement_value_usd == Decimal("40")
    assert result.report.net_pnl_usd.quantize(Decimal("0.01")) == Decimal("20.00")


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
    assert result.report.filled_entry_count == 1
    assert len(result.step_results) == 2
    assert result.step_results[1].outputs[0].cycle_result.risk_batch.rejected[0].reason == "duplicate_inventory"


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
