from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.orchestration import TemperaturePaperRuntime
from pm_path_arb.temperature.persistence import (
    FileDecisionLogStore,
    FileTemperatureRunStateStore,
    FileTemperatureSnapshotStore,
)
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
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
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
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


def test_temperature_paper_runtime_persists_run_and_cycle_artifacts(tmp_path) -> None:
    decision_log_store = FileDecisionLogStore(tmp_path / "decision_log.jsonl")
    run_state_store = FileTemperatureRunStateStore(tmp_path / "run_state")
    snapshot_store = FileTemperatureSnapshotStore(tmp_path / "snapshots")
    runtime = TemperaturePaperRuntime(
        decision_log_store=decision_log_store,
        run_state_store=run_state_store,
        snapshot_store=snapshot_store,
    )
    now = datetime.now(UTC)

    run, start_records = runtime.start(active_city_keys=["london"], now=now, run_id="paper-1")
    result, pricing_snapshot, cycle_summary = runtime.run_entry_cycle(
        run=run,
        event=_event(),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )
    stopped_run, stop_records = runtime.stop(run)

    assert run.mode is TemperatureRuntimeMode.PAPER
    assert run.status is TemperatureRunState.READY
    assert len(start_records) == 1
    assert result.execution_intents[0].action.value == "create"
    assert cycle_summary.run_id == "paper-1"
    assert pricing_snapshot.market_event_id == "event-1"
    assert stopped_run.status is TemperatureRunState.STOPPED
    assert len(stop_records) == 1

    loaded_run = run_state_store.load_run()
    assert loaded_run is not None
    assert loaded_run.status is TemperatureRunState.STOPPED
    assert len(run_state_store.load_transitions()) == 2

    assert snapshot_store.load_forecast_snapshot("forecast-1") is not None
    assert snapshot_store.load_distribution("dist-1") is not None
    assert snapshot_store.load_pricing_snapshot(pricing_snapshot.snapshot_id) is not None
    assert snapshot_store.load_cycle_summary(cycle_summary.summary_id) is not None
    decision_logs = decision_log_store.load_all()
    assert len(decision_logs) == 1
    assert decision_logs[0].entity_id == "event-1:token-1"
