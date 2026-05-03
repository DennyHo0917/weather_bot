from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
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
    TemperatureCityProfile,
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
                metadata={
                    "family": "open_meteo_family",
                    "wind_speed_max": Decimal("16"),
                    "wind_speed_afternoon_avg": Decimal("19"),
                    "humidity_avg": Decimal("72"),
                    "humidity_afternoon_avg": Decimal("78"),
                    "dew_point_avg_c": Decimal("12"),
                    "cloud_cover_avg": Decimal("48"),
                    "cloud_cover_afternoon_avg": Decimal("73"),
                    "precip_probability_max": Decimal("55"),
                    "precip_probability_afternoon_max": Decimal("62"),
                    "pressure_trend_3h": Decimal("-0.9"),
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
    assert result.same_day_no_skip_counts == {"execution_buy_no_disabled": 1}
    assert cycle_summary.run_id == "paper-1"
    assert cycle_summary.same_day_no_skip_counts == result.same_day_no_skip_counts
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
    loaded_cycle_summary = snapshot_store.load_cycle_summary(cycle_summary.summary_id)
    assert loaded_cycle_summary is not None
    assert loaded_cycle_summary.same_day_no_skip_counts == result.same_day_no_skip_counts
    decision_logs = decision_log_store.load_all()
    assert len(decision_logs) == 1
    assert decision_logs[0].entity_id == "event-1:token-1"


def test_temperature_paper_runtime_logs_applied_high_anchor_correction(tmp_path) -> None:
    decision_log_store = FileDecisionLogStore(tmp_path / "decision_log.jsonl")
    runtime = TemperaturePaperRuntime(decision_log_store=decision_log_store)
    now = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    run, _ = runtime.start(active_city_keys=["london"], now=now, run_id="paper-anchor-log")
    forecast_snapshot = _forecast_snapshot().model_copy(
        update={
            "built_at": now,
            "providers": [
                _forecast_snapshot().providers[0].model_copy(
                    update={
                        "provider_timestamp": now,
                        "fetched_at": now,
                    }
                )
            ],
        }
    )

    result, _pricing_snapshot, cycle_summary = runtime.run_entry_cycle(
        run=run,
        event=_event(),
        distribution=_distribution(),
        forecast_snapshot=forecast_snapshot,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.high_anchor_correction_paper_records) == 1
    assert len(cycle_summary.high_anchor_correction_paper_records) == 1
    decision_logs = decision_log_store.load_all()
    paper_logs = [
        record
        for record in decision_logs
        if record.decision_type == "same_day_high_anchor_correction_paper"
    ]
    assert len(paper_logs) == 1
    assert paper_logs[0].entity_type == "anchor_audit"
    assert paper_logs[0].decision_payload["outputs"]["paper_only"] is False
    assert paper_logs[0].decision_payload["outputs"]["applied_to_protected_anchor_buckets"] is True


def test_temperature_paper_runtime_persists_alpha_audit_when_enabled(tmp_path) -> None:
    runtime = TemperaturePaperRuntime(snapshot_store=FileTemperatureSnapshotStore(tmp_path / "snapshots"))
    now = datetime.now(UTC)
    run, _ = runtime.start(active_city_keys=["london"], now=now, run_id="paper-alpha")

    result, _pricing_snapshot, cycle_summary = runtime.run_entry_cycle(
        run=run,
        event=_event(),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=TemperatureAlphaConfig(enabled=True),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    snapshot_store = FileTemperatureSnapshotStore(tmp_path / "snapshots")
    assert result.alpha_result is not None
    assert cycle_summary.alpha_status is TemperatureAlphaStatus.BASELINE_ONLY
    audit = snapshot_store.load_alpha_audit(f"audit:event-1:{now.isoformat()}")
    assert audit is not None
    assert audit.alpha_status is TemperatureAlphaStatus.BASELINE_ONLY


def test_temperature_paper_runtime_persists_corrected_distribution_when_alpha_active(tmp_path) -> None:
    snapshot_store = FileTemperatureSnapshotStore(tmp_path / "snapshots")
    runtime = TemperaturePaperRuntime(snapshot_store=snapshot_store)
    now = datetime.now(UTC)
    run, _ = runtime.start(active_city_keys=["london"], now=now, run_id="paper-alpha-active")
    distribution = TemperatureDistribution(
        distribution_id="dist-alpha",
        city_key="london",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={20: Decimal("0.25"), 21: Decimal("0.75")},
        support_min_c=20,
        support_max_c=21,
        generated_at=now,
    )
    event = TemperatureMarketEvent(
        market_event_id="event-alpha",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-alpha",
        event_slug="evt-alpha",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-20",
                token_id="token-20",
                condition_id="condition-20",
                raw_label="20C",
                bucket_label="20C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("20"),
                upper_bound_c=Decimal("20"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.28"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-21",
                token_id="token-21",
                condition_id="condition-21",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.40"),
                best_ask=Decimal("0.46"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )

    result, pricing_snapshot, cycle_summary = runtime.run_entry_cycle(
        run=run,
        event=event,
        distribution=distribution,
        forecast_snapshot=_forecast_snapshot(),
        city_profile=TemperatureCityProfile(
            city_key="london",
            display_name="London",
            timezone="Europe/London",
            latitude=51.5072,
            longitude=-0.1276,
        ),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=TemperatureAlphaConfig(enabled=True),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.alpha_result is not None
    assert result.alpha_result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
    assert pricing_snapshot.distribution_id == result.alpha_result.corrected_distribution_id
    assert cycle_summary.corrected_distribution_id == result.alpha_result.corrected_distribution_id
    stored_distribution = snapshot_store.load_corrected_distribution(
        result.alpha_result.corrected_distribution_id
    )
    assert stored_distribution is not None
    assert (
        stored_distribution.probabilities_by_temp_c
        == result.alpha_result.corrected_distribution.probabilities_by_temp_c
    )
