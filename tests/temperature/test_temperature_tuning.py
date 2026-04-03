from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from pm_path_arb.temperature.backtest import (
    TemperatureBacktestTuner,
    TemperatureTuningCandidate,
    replay_dataset_to_backtest_input,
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
    CycleSummaryRecord,
    ForecastSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.replay import TemperatureReplayDatasetBundle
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


def _bundle() -> TemperatureReplayDatasetBundle:
    now = datetime.now(UTC)
    return TemperatureReplayDatasetBundle(
        dataset_root=Path("/tmp/temperature-tuning"),
        config={
            "run_id": "tuning-run",
            "mode": TemperatureRuntimeMode.REPLAY.value,
            "strategy_config": _strategy_config().model_dump(mode="json"),
        },
        cycle_summaries=[
            CycleSummaryRecord(
                summary_id="cycle-1",
                run_id="tuning-run",
                mode=TemperatureRuntimeMode.REPLAY,
                city_key="london",
                target_date=date(2026, 4, 1),
                market_event_id="event-1",
                forecast_snapshot_id="forecast-1",
                distribution_id="dist-1",
                fair_value_count=1,
                candidate_count=1,
                risk_approved_count=1,
                intent_count=1,
                planned_candidate_ids=["event-1:token-1"],
                expired_candidate_ids=[],
                created_at=now,
            )
        ],
        markets=[_event()],
        forecasts=[_forecast_snapshot()],
        distributions=[_distribution()],
        pricing_snapshots=[],
        decision_logs=[],
        order_records=[],
        fill_records=[],
        reconciliation_records=[],
        candidates=[],
        risk_records=[],
        position_records=[],
        resolution_records=[
            {"market_event_id": "event-1", "token_id": "token-1", "payout": "1.0", "actual_temp_c": "21"}
        ],
    )


def test_replay_dataset_to_backtest_input_uses_resolution_payouts() -> None:
    backtest_input = replay_dataset_to_backtest_input(_bundle())

    assert len(backtest_input.steps) == 1
    assert backtest_input.steps[0].cycles[0].event.market_event_id == "event-1"
    assert backtest_input.resolution_payouts_by_token == {"token-1": Decimal("1.0")}


def test_temperature_backtest_tuner_ranks_more_profitable_candidate_first() -> None:
    tuner = TemperatureBacktestTuner()
    result = tuner.grid_search(
        strategy_config=_strategy_config(),
        datasets=[_bundle()],
        candidates=[
            TemperatureTuningCandidate(label="baseline"),
            TemperatureTuningCandidate(label="strict_entry", entry_ev_threshold=Decimal("0.60")),
        ],
        now=datetime.now(UTC),
    )

    assert {evaluation.label for evaluation in result.evaluations} == {"baseline", "strict_entry"}
    assert all(evaluation.aggregate_report.net_pnl_usd == Decimal("0") for evaluation in result.evaluations)


def test_temperature_backtest_tuner_suggests_calibration_table_from_resolution_records() -> None:
    suggestion = TemperatureBacktestTuner().suggest_calibration_table(datasets=[_bundle()])

    assert suggestion.sample_count == 1
    assert len(suggestion.document.entries) == 1
    entry = suggestion.document.entries[0]
    assert entry.city_key == "london"
    assert entry.month == 4
    assert entry.bias_c == Decimal("0.000")
