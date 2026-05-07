from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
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
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.replay import (
    FileTemperatureReplayDataset,
    TemperatureReplayDatasetBundle,
    TemperatureReplayRunner,
)
from pm_path_arb.temperature.orchestration import (
    TemperaturePaperCycleInput,
    TemperaturePaperRuntime,
    TemperaturePaperScheduler,
)
from pm_path_arb.temperature.persistence import FileDecisionLogStore
from pm_path_arb.temperature.persistence.decision_log import build_decision_log_record
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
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
                metadata={
                    "family": "open_meteo_family",
                    "wind_speed_max": Decimal("16"),
                    "humidity_avg": Decimal("70"),
                    "dew_point_avg_c": Decimal("12"),
                    "cloud_cover_avg": Decimal("40"),
                    "precip_probability_max": Decimal("35"),
                },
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
        alpha=TemperatureAlphaConfig(enabled=True),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.REPLAY),
    )


def test_temperature_replay_dataset_and_runner_reproduce_decisions(tmp_path) -> None:
    strategy_config = _strategy_config()
    decision_log_store = FileDecisionLogStore(tmp_path / "decision_log.jsonl")
    runtime = TemperaturePaperRuntime(decision_log_store=decision_log_store)
    scheduler = TemperaturePaperScheduler(runtime=runtime)
    now = datetime.now(UTC)
    run, _ = runtime.start(active_city_keys=["london"], now=now, run_id="replay-run")
    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event(),
                distribution=_distribution(),
                forecast_snapshot=_forecast_snapshot(),
                city_profile=TemperatureCityProfile(
                    city_key="london",
                    display_name="London",
                    timezone="Europe/London",
                    latitude=51.5072,
                    longitude=-0.1276,
                ),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=strategy_config.pricing,
        execution=strategy_config.execution,
        risk=strategy_config.risk,
        forecast=strategy_config.forecast,
        now=now,
    )

    dataset_store = FileTemperatureReplayDataset(tmp_path / "replay")
    dataset_dir = dataset_store.export_batch(
        run=run,
        strategy_config=strategy_config,
        batch_result=batch,
        decision_log_store=decision_log_store,
    )
    bundle = dataset_store.load(run_id="replay-run")
    report = TemperatureReplayRunner().run(dataset=bundle, replayed_at=now)

    assert dataset_dir.exists()
    assert (dataset_dir / "corrected_distributions.jsonl").exists()
    assert (dataset_dir / "feature_vectors.jsonl").exists()
    assert (dataset_dir / "alpha_estimates.jsonl").exists()
    assert (dataset_dir / "alpha_scores.jsonl").exists()
    assert (dataset_dir / "alpha_audits.jsonl").exists()
    assert (dataset_dir / "yes_band_paper_journal.jsonl").exists()
    assert len(bundle.corrected_distributions) == 1
    assert len(bundle.feature_vectors) == 1
    assert len(bundle.alpha_estimates) == 1
    assert len(bundle.alpha_scores) == 1
    assert len(bundle.alpha_audits) == 1
    assert bundle.yes_band_paper_records == []
    assert report.matched is True
    assert len(report.cycle_reports) == 1
    assert report.cycle_reports[0].expected_planned_candidate_ids == ["event-1:token-1"]


def test_temperature_replay_runner_rebuilds_exposure_by_timestamp() -> None:
    strategy_config = _strategy_config()
    now = datetime.now(UTC)
    bundle = TemperatureReplayDatasetBundle(
        dataset_root=Path("/tmp/replay-runner"),
        config={
            "run_id": "replay-runner-2",
            "mode": TemperatureRuntimeMode.REPLAY.value,
            "strategy_config": strategy_config.model_dump(mode="json"),
        },
        cycle_summaries=[
            CycleSummaryRecord(
                summary_id="cycle-1",
                run_id="replay-runner-2",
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
            ),
            CycleSummaryRecord(
                summary_id="cycle-2",
                run_id="replay-runner-2",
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
                created_at=now + timedelta(hours=1),
            ),
        ],
        markets=[_event()],
        forecasts=[_forecast_snapshot()],
        distributions=[_distribution()],
        pricing_snapshots=[],
        decision_logs=[
            build_decision_log_record(
                run_id="replay-runner-2",
                entity_type="candidate",
                entity_id="event-1:token-1",
                city_key="london",
                target_date=date(2026, 4, 1),
                token_id="token-1",
                decision_type="entry_cycle",
                inputs={},
                outputs={"intent_action": "create"},
                reasons=["risk_approved_entry"],
                state_before={"candidate_state": "priced"},
                state_after={"candidate_state": "execution_planned"},
                created_at=now,
            )
        ],
        order_records=[],
        fill_records=[],
        reconciliation_records=[],
        candidates=[],
        risk_records=[],
        position_records=[],
        resolution_records=[],
    )

    report = TemperatureReplayRunner().run(dataset=bundle, replayed_at=now)

    assert report.matched is True
    assert len(report.cycle_reports) == 2
    assert report.cycle_reports[1].matched is True
    assert report.cycle_reports[1].actual_planned_candidate_ids == ["event-1:token-1"]
