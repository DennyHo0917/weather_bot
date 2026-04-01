from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.execution import PaperFillModel, TemperaturePaperExecutionSimulator
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.orchestration import (
    TemperaturePaperCycleInput,
    TemperaturePaperRuntime,
    TemperaturePaperScheduler,
)
from pm_path_arb.temperature.persistence import FileDecisionLogStore, FileExecutionJournalStore
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureBucketShape,
    TemperatureMetric,
    TemperatureMarketState,
)


def _event(event_id: str, token_id: str, city_key: str) -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id=event_id,
        city_key=city_key,
        display_name=city_key.title(),
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id=f"evt-{event_id}",
        event_slug=event_id,
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{token_id}",
                token_id=token_id,
                condition_id=f"cond-{token_id}",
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


def _forecast_snapshot(snapshot_id: str, city_key: str, high: str) -> ForecastSnapshot:
    now = datetime.now(UTC)
    return ForecastSnapshot(
        forecast_snapshot_id=snapshot_id,
        city_key=city_key,
        target_date=date(2026, 4, 1),
        providers=[
            ProviderForecast(
                provider_forecast_id=f"pf-{snapshot_id}",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal(high),
            )
        ],
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )


def _distribution(distribution_id: str, city_key: str, temp_c: int) -> TemperatureDistribution:
    return TemperatureDistribution(
        distribution_id=distribution_id,
        city_key=city_key,
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={temp_c: Decimal("1.0")},
        support_min_c=temp_c,
        support_max_c=temp_c,
        generated_at=datetime.now(UTC),
    )


def test_temperature_paper_scheduler_runs_deterministic_batch_and_updates_ledger(tmp_path) -> None:
    runtime = TemperaturePaperRuntime(
        decision_log_store=FileDecisionLogStore(tmp_path / "decision_log.jsonl"),
    )
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.TOP_OF_BOOK)
    scheduler = TemperaturePaperScheduler(
        runtime=runtime,
        simulator=simulator,
        execution_journal_store=FileExecutionJournalStore(tmp_path / "journals"),
    )
    now = datetime.now(UTC)
    run, _ = runtime.start(active_city_keys=["london", "manchester"], now=now, run_id="paper-batch")

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event("event-2", "token-2", "manchester"),
                distribution=_distribution("dist-2", "manchester", 21),
                forecast_snapshot=_forecast_snapshot("forecast-2", "manchester", "21"),
            ),
            TemperaturePaperCycleInput(
                event=_event("event-1", "token-1", "london"),
                distribution=_distribution("dist-1", "london", 21),
                forecast_snapshot=_forecast_snapshot("forecast-1", "london", "21"),
            ),
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(max_global_notional_usd=Decimal("120")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert [output.cycle_input.event.market_event_id for output in batch.outputs] == ["event-1", "event-2"]
    assert len(batch.outputs) == 2
    assert len(batch.ledger.positions) == 2
    assert batch.outputs[0].execution_result is not None
    assert batch.outputs[0].execution_result.intent_results[0].filled is True
    assert batch.exposure.global_notional_usd.quantize(Decimal("0.01")) == Decimal("40.00")
