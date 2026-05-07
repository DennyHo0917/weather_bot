from datetime import UTC, date, datetime, time
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.execution import (
    PaperExecutionBatchResult,
    PaperExecutionLedger,
    PaperFillModel,
    PaperExecutionIntentResult,
    TemperaturePaperExecutionSimulator,
)
from pm_path_arb.temperature.models import (
    ExecutionIntent,
    ForecastSnapshot,
    OfficialForecastSnapshot,
    OfficialObservationSnapshot,
    PositionThesis,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperatureOrder,
    TradeCandidate,
)
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.models.system import (
    CycleSummaryRecord,
    PricingSnapshot,
    TemperatureRun,
)
from pm_path_arb.temperature.orchestration import (
    TemperatureInventoryMaintenanceService,
    TemperatureMaintenanceCycleResult,
    TemperaturePaperCycleInput,
    TemperaturePaperRuntime,
    TemperaturePaperScheduler,
)
from pm_path_arb.temperature.orchestration.cycle import TemperatureEntryCycleResult
from pm_path_arb.temperature.persistence import FileDecisionLogStore, FileExecutionJournalStore
from pm_path_arb.temperature.risk.limits import CandidateEnvelope, RiskApprovedCandidate, RiskDecision
from pm_path_arb.temperature.risk import RiskEvaluationBatch, TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import (
    CandidateRiskStatus,
    CandidateState,
    ExecutionIntentAction,
    ForecastLifecycleState,
    PositionState,
    PreBreakoutPaperState,
    ProviderKind,
    ProviderStatus,
    ResolutionState,
    TemperatureAlphaStatus,
    TemperatureEntrySource,
    TemperatureBucketShape,
    TemperatureMetric,
    TemperatureMarketState,
    TemperatureOrderState,
    TemperatureRunState,
    TemperatureRuntimeMode,
    YesBandPaperState,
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


def _no_event(event_id: str, no_token_id: str, city_key: str) -> TemperatureMarketEvent:
    yes_token_id = f"yes-{no_token_id}"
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
                bucket_market_id=f"bucket-{no_token_id}",
                token_id=yes_token_id,
                yes_token_id=yes_token_id,
                no_token_id=no_token_id,
                condition_id=f"cond-{no_token_id}",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.76"),
                best_ask=Decimal("0.80"),
                no_best_bid=Decimal("0.20"),
                no_best_ask=Decimal("0.24"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )


def _exact_no_event(
    event_id: str,
    *,
    city_key: str,
    timezone: str,
    target_date: date,
    buckets: list[int],
) -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id=event_id,
        city_key=city_key,
        display_name=city_key.title(),
        timezone=timezone,
        target_date=target_date,
        event_id=f"evt-{event_id}",
        event_slug=event_id,
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone=timezone,
            metric=TemperatureMetric.DAILY_HIGH,
            station_id=f"{city_key.upper()}-TEST",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{value}-{event_id}",
                token_id=f"yes-token-{value}-{event_id}",
                yes_token_id=f"yes-token-{value}-{event_id}",
                no_token_id=f"no-token-{value}-{event_id}",
                condition_id=f"condition-{value}-{event_id}",
                raw_label=f"{value}C",
                bucket_label=f"{value}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(value),
                upper_bound_c=Decimal(value),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for value in buckets
        ],
    )


def _buy_no_position(token_id: str, *, now: datetime) -> PositionThesis:
    return PositionThesis(
        position_id=f"pos:{token_id}",
        token_id=token_id,
        status=PositionState.OPEN,
        resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
        entry_fair_value=Decimal("1"),
        latest_fair_value=Decimal("1"),
        entry_distribution_id="dist-entry",
        latest_distribution_id="dist-latest",
        entry_price=Decimal("0.95"),
        current_price=Decimal("0.95"),
        open_size=Decimal("15"),
        created_at=now,
        updated_at=now,
    )


def _buy_no_exit_fair_value(token_id: str, *, pricing_id: str) -> BucketFairValue:
    return BucketFairValue(
        pricing_id=pricing_id,
        token_id=token_id,
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.95"),
        exit_price_target=Decimal("0.95"),
        ev_net_entry=Decimal("0"),
        ev_net_exit=Decimal("-0.01"),
        explanation=PricingExplanation(
            provider_ids=["open_meteo"],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.95"),
            exit_price_assumption=Decimal("0.95"),
        ),
    )


def _forecast_snapshot(
    snapshot_id: str,
    city_key: str,
    high: str,
    *,
    official_observation: OfficialObservationSnapshot | None = None,
    official_forecast: OfficialForecastSnapshot | None = None,
    providers: list[ProviderForecast] | None = None,
) -> ForecastSnapshot:
    now = datetime.now(UTC)
    return ForecastSnapshot(
        forecast_snapshot_id=snapshot_id,
        city_key=city_key,
        target_date=date(2026, 4, 1),
        providers=providers
        or [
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
        official_observation=official_observation,
        official_forecast=official_forecast,
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )


def _pre_breakout_observation(
    *,
    observation_id: str,
    target_date: date,
    fetched_at: datetime,
    observed_high_bucket: int,
    finalized: bool,
) -> OfficialObservationSnapshot:
    return OfficialObservationSnapshot(
        observation_id=observation_id,
        source_name="wunderground.com",
        status="success",
        target_date=target_date,
        fetched_at=fetched_at,
        observed_high_c=Decimal(observed_high_bucket),
        observed_high_ref=Decimal(observed_high_bucket),
        observed_high_bucket_c=observed_high_bucket,
        latest_observed_temp_c=Decimal(observed_high_bucket),
        latest_observed_temp_ref=Decimal(observed_high_bucket),
        latest_observed_bucket_c=observed_high_bucket,
        latest_observed_at=fetched_at,
        new_high_detected=True,
        new_high_at=fetched_at,
        observation_finalized=finalized,
        metadata={
            "temperature_trend_signal": {
                "basis": "audit_only",
                "direction": "warming",
                "warming_evidence_count": 2,
                "cooling_evidence_count": 0,
                "evidence": [
                    {
                        "name": "latest_observation_change",
                        "direction": "warming",
                        "source_name": "wunderground.com",
                    },
                    {
                        "name": "latest_observation_at_observed_high",
                        "direction": "supporting",
                        "source_name": "wunderground.com",
                    },
                ],
            }
        },
    )


def _pre_breakout_forecast(
    *,
    forecast_id: str,
    target_date: date,
    fetched_at: datetime,
    peak_local_time: str = "15:00",
) -> OfficialForecastSnapshot:
    return OfficialForecastSnapshot(
        forecast_id=forecast_id,
        source_name="wunderground.com",
        target_date=target_date,
        fetched_at=fetched_at,
        predicted_high_c=Decimal("22"),
        predicted_high_ref=Decimal("22"),
        reference_unit="C",
        metadata={"predicted_peak_local_time": peak_local_time},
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


def _hourly_point(
    local_time: str,
    *,
    temp_c: str,
    cloud_cover_text: str | None = None,
    cloud_base_ft: int | None = None,
    condition: str | None = None,
    raw_report: str | None = None,
) -> HourlyTemperaturePoint:
    local_dt = datetime.fromisoformat(local_time)
    return HourlyTemperaturePoint(
        ts_utc=local_dt.astimezone(UTC),
        temp_c=Decimal(temp_c),
        condition=condition,
        cloud_cover_text=cloud_cover_text,
        cloud_base_ft=cloud_base_ft,
        raw_report=raw_report,
    )


def test_temperature_paper_scheduler_journals_pre_breakout_lifecycle(tmp_path) -> None:
    runtime = TemperaturePaperRuntime()
    journal_store = FileExecutionJournalStore(tmp_path / "journals")
    scheduler = TemperaturePaperScheduler(
        runtime=runtime,
        execution_journal_store=journal_store,
    )
    target_date = date(2026, 4, 1)
    open_at = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    settle_at = datetime(2026, 4, 1, 16, 0, tzinfo=UTC)
    run, _ = runtime.start(
        active_city_keys=["london"],
        now=open_at,
        run_id="run-pre-breakout-paper",
    )
    event = _exact_no_event(
        "event-pre-breakout-paper",
        city_key="london",
        timezone="Europe/London",
        target_date=target_date,
        buckets=[21, 22],
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.49"),
                        "no_best_ask": Decimal("0.50"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.49"), quantity=Decimal("4")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.50"), quantity=Decimal("3")),
                        ),
                    }
                )
                if bucket.bucket_label == "21C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    open_input = TemperaturePaperCycleInput(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-pre-breakout-open",
            city_key="london",
            target_date=target_date,
            probabilities_by_temp_c={21: Decimal("0.20"), 22: Decimal("0.80")},
            support_min_c=21,
            support_max_c=22,
            generated_at=open_at,
        ),
        forecast_snapshot=_forecast_snapshot(
            "forecast-pre-breakout-open",
            "london",
            "22",
            official_observation=_pre_breakout_observation(
                observation_id="obs-pre-breakout-open",
                target_date=target_date,
                fetched_at=open_at,
                observed_high_bucket=21,
                finalized=False,
            ),
            official_forecast=_pre_breakout_forecast(
                forecast_id="official-pre-breakout-open",
                target_date=target_date,
                fetched_at=open_at,
            ),
        ),
    )

    def run_pre_breakout_batch(cycle_input: TemperaturePaperCycleInput, *, at: datetime) -> None:
        scheduler.run_batch(
            run=run,
            cycle_inputs=[cycle_input],
            exposure=TemperatureExposureSnapshot(),
            kill_switch=TemperatureKillSwitchState(),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(
                buy_no=True,
                pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
                pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
            ),
            risk=TemperatureRiskConfig(
                order_shares=Decimal("10"),
                max_order_notional_usd=Decimal("100"),
                max_bucket_notional_usd=Decimal("500"),
                max_event_notional_usd=Decimal("500"),
                max_city_day_notional_usd=Decimal("500"),
                max_global_notional_usd=Decimal("500"),
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            now=at,
        )

    run_pre_breakout_batch(open_input, at=open_at)
    run_pre_breakout_batch(open_input, at=open_at)

    opened_records = journal_store.load_pre_breakout_paper_records()
    assert [record.state for record in opened_records] == [
        PreBreakoutPaperState.OPENED,
    ]
    assert {record.channel for record in opened_records} == {"taker"}
    assert opened_records[0].payload["no_best_ask_size"] == "3"
    assert opened_records[0].payload["taker_executable_size"] == "3"

    settled_input = open_input.model_copy(
        update={
            "forecast_snapshot": _forecast_snapshot(
                "forecast-pre-breakout-settled",
                "london",
                "22",
                official_observation=_pre_breakout_observation(
                    observation_id="obs-pre-breakout-settled",
                    target_date=target_date,
                    fetched_at=settle_at,
                    observed_high_bucket=22,
                    finalized=False,
                ),
                official_forecast=_pre_breakout_forecast(
                    forecast_id="official-pre-breakout-settled",
                    target_date=target_date,
                    fetched_at=settle_at,
                ),
            )
        }
    )
    run_pre_breakout_batch(settled_input, at=settle_at)

    records = journal_store.load_pre_breakout_paper_records()
    assert [record.state for record in records] == [
        PreBreakoutPaperState.OPENED,
        PreBreakoutPaperState.SETTLED,
    ]
    settled_records = [record for record in records if record.state is PreBreakoutPaperState.SETTLED]
    assert {record.channel for record in settled_records} == {"taker"}
    assert {record.outcome for record in settled_records} == {"won"}
    assert {record.reason for record in settled_records} == {
        "official_observation_breakout_reached"
    }
    assert {record.observation_finalized for record in settled_records} == {False}
    assert {record.final_observed_high_bucket for record in settled_records} == {22}
    assert {record.pnl_per_share for record in settled_records} == {
        Decimal("0.50"),
    }


def test_temperature_paper_scheduler_journals_yes_band_paper_lifecycle(tmp_path) -> None:
    runtime = TemperaturePaperRuntime()
    journal_store = FileExecutionJournalStore(tmp_path / "journals")
    scheduler = TemperaturePaperScheduler(
        runtime=runtime,
        execution_journal_store=journal_store,
    )
    target_date = date(2026, 4, 1)
    open_at = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    settle_at = datetime(2026, 4, 1, 16, 0, tzinfo=UTC)
    run, _ = runtime.start(
        active_city_keys=["london"],
        now=open_at,
        run_id="run-yes-band-paper",
    )
    event = _exact_no_event(
        "event-yes-band-paper",
        city_key="london",
        timezone="Europe/London",
        target_date=target_date,
        buckets=[34, 35, 36, 37],
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "ask_levels": (
                            PriceLevel(price=Decimal("0.05"), quantity=Decimal("20")),
                        ),
                    }
                )
                if bucket.bucket_label in {"34C", "35C", "36C"}
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    def forecast_snapshot(
        snapshot_id: str,
        *,
        at: datetime,
        observed_high_bucket: int,
        finalized: bool,
    ) -> ForecastSnapshot:
        return _forecast_snapshot(
            snapshot_id,
            "london",
            "35",
            official_observation=_pre_breakout_observation(
                observation_id=f"obs-{snapshot_id}",
                target_date=target_date,
                fetched_at=at,
                observed_high_bucket=observed_high_bucket,
                finalized=finalized,
            ),
            official_forecast=OfficialForecastSnapshot(
                forecast_id=f"official-{snapshot_id}",
                source_name="wunderground.com",
                target_date=target_date,
                fetched_at=at,
                predicted_high_c=Decimal("35"),
                predicted_high_ref=Decimal("35"),
                reference_unit="C",
                metadata={"predicted_peak_local_time": "15:00"},
            ),
        )

    def cycle_input(snapshot_id: str, *, at: datetime, observed_high_bucket: int, finalized: bool):
        return TemperaturePaperCycleInput(
            event=event,
            distribution=TemperatureDistribution(
                distribution_id=f"dist-{snapshot_id}",
                city_key="london",
                target_date=target_date,
                probabilities_by_temp_c={
                    34: Decimal("0.30"),
                    35: Decimal("0.30"),
                    36: Decimal("0.30"),
                    37: Decimal("0.10"),
                },
                support_min_c=34,
                support_max_c=37,
                generated_at=at,
            ),
            forecast_snapshot=forecast_snapshot(
                snapshot_id,
                at=at,
                observed_high_bucket=observed_high_bucket,
                finalized=finalized,
            ),
            allow_buy_yes=False,
            skip_inventory_maintenance=True,
        )

    def run_yes_batch(cycle_input_: TemperaturePaperCycleInput, *, at: datetime):
        return scheduler.run_batch(
            run=run,
            cycle_inputs=[cycle_input_],
            exposure=TemperatureExposureSnapshot(),
            kill_switch=TemperatureKillSwitchState(),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(buy_no=True),
            risk=TemperatureRiskConfig(
                order_shares=Decimal("10"),
                max_order_notional_usd=Decimal("100"),
                max_bucket_notional_usd=Decimal("500"),
                max_event_notional_usd=Decimal("500"),
                max_city_day_notional_usd=Decimal("500"),
                max_global_notional_usd=Decimal("500"),
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            now=at,
        )

    open_input = cycle_input(
        "yes-band-open",
        at=open_at,
        observed_high_bucket=34,
        finalized=False,
    )
    open_result = run_yes_batch(open_input, at=open_at)
    duplicate_result = run_yes_batch(open_input, at=open_at)

    opened_records = journal_store.load_yes_band_paper_records()
    assert [record.state for record in opened_records] == [YesBandPaperState.OPENED]
    opened_record = opened_records[0]
    assert opened_record.bucket_labels == ["34C", "35C", "36C"]
    assert opened_record.bucket_token_ids == [
        "yes-token-34-event-yes-band-paper",
        "yes-token-35-event-yes-band-paper",
        "yes-token-36-event-yes-band-paper",
    ]
    assert opened_record.entry_price == Decimal("0.15")
    assert opened_record.simulated_size == Decimal("20")
    assert open_result.yes_band_paper_counts["yes_band_paper_opened"] == 1
    assert duplicate_result.yes_band_paper_counts["yes_band_paper_open_skip_duplicate"] == 1

    settle_result = run_yes_batch(
        cycle_input(
            "yes-band-settled",
            at=settle_at,
            observed_high_bucket=35,
            finalized=True,
        ),
        at=settle_at,
    )

    records = journal_store.load_yes_band_paper_records()
    assert [record.state for record in records] == [
        YesBandPaperState.OPENED,
        YesBandPaperState.SETTLED,
    ]
    settled_records = [record for record in records if record.state is YesBandPaperState.SETTLED]
    assert {record.outcome for record in settled_records} == {"won"}
    assert {record.reason for record in settled_records} == {"official_observation_finalized"}
    assert {record.final_observed_high_bucket for record in settled_records} == {35}
    assert {record.pnl_per_share for record in settled_records} == {Decimal("0.85")}
    assert {record.pnl_total for record in settled_records} == {Decimal("17.00")}
    assert settle_result.yes_band_paper_counts["yes_band_paper_settled"] == 1
    assert journal_store.load_order_records() == []


def test_temperature_paper_scheduler_blocks_pre_breakout_live_after_settled_loss(tmp_path) -> None:
    runtime = TemperaturePaperRuntime()
    journal_store = FileExecutionJournalStore(tmp_path / "journals")
    scheduler = TemperaturePaperScheduler(
        runtime=runtime,
        simulator=TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.TOP_OF_BOOK),
        execution_journal_store=journal_store,
    )
    target_date = date(2026, 4, 1)
    open_at = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    settle_at = datetime(2026, 4, 1, 13, 0, tzinfo=UTC)
    reentry_at = datetime(2026, 4, 1, 13, 30, tzinfo=UTC)
    run, _ = runtime.start(
        active_city_keys=["london"],
        now=open_at,
        run_id="run-pre-breakout-settled-loss-block",
    )
    event = _exact_no_event(
        "event-pre-breakout-settled-loss-block",
        city_key="london",
        timezone="Europe/London",
        target_date=target_date,
        buckets=[21, 22],
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.49"),
                        "no_best_ask": Decimal("0.50"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.49"), quantity=Decimal("6")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.50"), quantity=Decimal("6")),
                        ),
                    }
                )
                if bucket.bucket_label == "21C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    def cycle_input(snapshot_id: str, *, at: datetime, finalized: bool) -> TemperaturePaperCycleInput:
        return TemperaturePaperCycleInput(
            event=event,
            distribution=TemperatureDistribution(
                distribution_id=f"dist-{snapshot_id}",
                city_key="london",
                target_date=target_date,
                probabilities_by_temp_c={21: Decimal("1")},
                support_min_c=21,
                support_max_c=21,
                generated_at=at,
            ),
            forecast_snapshot=_forecast_snapshot(
                snapshot_id,
                "london",
                "22",
                official_observation=_pre_breakout_observation(
                    observation_id=f"obs-{snapshot_id}",
                    target_date=target_date,
                    fetched_at=at,
                    observed_high_bucket=21,
                    finalized=finalized,
                ),
                official_forecast=_pre_breakout_forecast(
                    forecast_id=f"official-{snapshot_id}",
                    target_date=target_date,
                    fetched_at=at,
                    peak_local_time="15:00",
                ),
            ),
            allow_buy_yes=False,
            skip_inventory_maintenance=True,
        )

    def run_batch(
        cycle_input_: TemperaturePaperCycleInput,
        *,
        at: datetime,
        pre_breakout_order_shares: Decimal | None = None,
    ) -> None:
        scheduler.run_batch(
            run=run,
            cycle_inputs=[cycle_input_],
            exposure=TemperatureExposureSnapshot(),
            kill_switch=TemperatureKillSwitchState(),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(
                buy_no=True,
                pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
                pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
            ),
            risk=TemperatureRiskConfig(
                order_shares=Decimal("10"),
                pre_breakout_order_shares=pre_breakout_order_shares,
                max_order_notional_usd=Decimal("100"),
                max_bucket_notional_usd=Decimal("500"),
                max_event_notional_usd=Decimal("500"),
                max_city_day_notional_usd=Decimal("500"),
                max_global_notional_usd=Decimal("500"),
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            now=at,
        )

    run_batch(cycle_input("pre-breakout-open", at=open_at, finalized=False), at=open_at)
    run_batch(cycle_input("pre-breakout-lost", at=settle_at, finalized=True), at=settle_at)
    result = scheduler.run_batch(
        run=run,
        cycle_inputs=[cycle_input("pre-breakout-reentry", at=reentry_at, finalized=False)],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
            pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pre_breakout_order_shares=Decimal("5"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=reentry_at,
    )

    latest_records = journal_store.load_latest_pre_breakout_paper_records()
    assert {record.state for record in latest_records.values()} == {PreBreakoutPaperState.SETTLED}
    assert {record.outcome for record in latest_records.values()} == {"lost"}
    assert (
        result.ordinary_buy_no_path_counts[
            "scheduler_pre_breakout_intent_blocked_by_settled_loss"
        ]
        == 1
    )
    pre_breakout_order_records = [
        record
        for record in journal_store.load_order_records()
        if record.entry_source == TemperatureEntrySource.PRE_BREAKOUT
    ]
    assert pre_breakout_order_records == []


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
    assert len(batch.ledger.positions) == 0
    assert batch.outputs[0].execution_result is None
    assert batch.outputs[0].cycle_result.planned_candidates[0].side == "buy_yes"
    assert batch.exposure.global_notional_usd == Decimal("0")


def test_temperature_inventory_maintenance_lists_passive_exit_when_position_reaches_order_shares() -> None:
    now = datetime.now(UTC)
    ledger = PaperExecutionLedger(
        positions={
            "token-exit": PositionThesis(
                position_id="pos:token-exit",
                token_id="token-exit",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.39"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.21"),
                current_price=Decimal("0.23"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-exit",
            token_id="token-exit",
            bucket_probability=Decimal("0.40"),
            fair_value=Decimal("0.40"),
            entry_price_target=Decimal("0.23"),
            exit_price_target=Decimal("0.56"),
            ev_net_entry=Decimal("0.02"),
            ev_net_exit=Decimal("-0.01"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0.01"),
                stale_penalty=Decimal("0"),
                entry_price_assumption=Decimal("0.21"),
                exit_price_assumption=Decimal("0.55"),
            ),
        )
    ]

    result = TemperatureInventoryMaintenanceService().review_event(
        event=_event("event-exit", "token-exit", "london"),
        fair_values=fair_values,
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action.value == "exit"
    assert result.execution_intents[0].reason == "passive_exit"
    assert result.execution_intents[0].size == Decimal("15")


def test_temperature_inventory_maintenance_does_not_use_breakout_inventory_to_trigger_passive_exit() -> None:
    now = datetime.now(UTC)
    ledger = PaperExecutionLedger(
        positions={
            "token-exit": PositionThesis(
                position_id="pos:token-exit",
                token_id="token-exit",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.39"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.21"),
                current_price=Decimal("0.23"),
                open_size=Decimal("26"),
                ordinary_open_size=Decimal("20"),
                breakout_open_size=Decimal("6"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-exit",
            token_id="token-exit",
            bucket_probability=Decimal("0.40"),
            fair_value=Decimal("0.40"),
            entry_price_target=Decimal("0.23"),
            exit_price_target=Decimal("0.56"),
            ev_net_entry=Decimal("0.02"),
            ev_net_exit=Decimal("0.03"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0.01"),
                stale_penalty=Decimal("0"),
                entry_price_assumption=Decimal("0.21"),
                exit_price_assumption=Decimal("0.55"),
            ),
        )
    ]

    result = TemperatureInventoryMaintenanceService().review_event(
        event=_event("event-exit", "token-exit", "london"),
        fair_values=fair_values,
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("26"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"


def test_temperature_inventory_maintenance_synthesizes_exit_for_held_no_token_without_fair_value() -> None:
    now = datetime.now(UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-no-exit",
        city_key="toronto",
        display_name="Toronto",
        timezone="America/Toronto",
        target_date=date(2026, 4, 4),
        event_id="evt-no-exit",
        event_slug="evt-no-exit",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Toronto",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="CYYZ",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-31",
                token_id="yes-token-31",
                yes_token_id="yes-token-31",
                no_token_id="no-token-31",
                condition_id="condition-31",
                raw_label="31C",
                bucket_label="31C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("31"),
                upper_bound_c=Decimal("31"),
                best_bid=Decimal("0.02"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-31": PositionThesis(
                position_id="pos:no-token-31",
                token_id="no-token-31",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[],
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action.value == "exit"
    assert result.execution_intents[0].reason == "passive_exit"
    assert result.execution_intents[0].price == Decimal("0.99")


def test_temperature_inventory_maintenance_cancels_resting_exits_when_observation_guard_is_stale() -> None:
    now = datetime.now(UTC)
    event = _no_event("event-paused", "token-paused", "london")
    ledger = PaperExecutionLedger(
        open_orders={
            "exit-paused": TemperatureOrder(
                order_id="exit-paused",
                token_id="token-paused",
                side=Side.SELL,
                status=TemperatureOrderState.RESTING,
                position_id="pos-paused",
                price=Decimal("0.99"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-paused": PositionThesis(
                position_id="pos-paused",
                token_id="token-paused",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.40"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.24"),
                current_price=Decimal("0.24"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-paused",
                token_id="token-paused",
                bucket_probability=Decimal("0.40"),
                fair_value=Decimal("0.40"),
                entry_price_target=Decimal("0.24"),
                exit_price_target=Decimal("0.56"),
                ev_net_entry=Decimal("0.02"),
                ev_net_exit=Decimal("-0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo"],
                    fee_cost=Decimal("0"),
                    fill_penalty=Decimal("0.01"),
                    stale_penalty=Decimal("0"),
                    entry_price_assumption=Decimal("0.24"),
                    exit_price_assumption=Decimal("0.55"),
                ),
            )
        ],
        forecast_snapshot=_forecast_snapshot("forecast-paused", "london", "21").model_copy(
            update={
                "official_observation_trading_ok": False,
                "official_observation_trading_reason": "official_observation_stale_after_first_point",
            }
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.CANCEL
    assert result.execution_intents[0].reason == "official_observation_stale_after_first_point"
    assert result.execution_intents[0].order_id == "exit-paused"


def test_temperature_inventory_maintenance_cancels_entry_without_forcing_exit_when_observation_guard_is_stale() -> None:
    now = datetime.now(UTC)
    event = _no_event("event-paused-entry", "token-paused-entry", "london")
    ledger = PaperExecutionLedger(
        open_orders={
            "entry-paused": TemperatureOrder(
                order_id="entry-paused",
                token_id="token-paused-entry",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="candidate-paused",
                price=Decimal("0.24"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-paused-entry": PositionThesis(
                position_id="pos-paused-entry",
                token_id="token-paused-entry",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.40"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.24"),
                current_price=Decimal("0.24"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-paused-entry",
                token_id="token-paused-entry",
                bucket_probability=Decimal("0.40"),
                fair_value=Decimal("0.40"),
                entry_price_target=Decimal("0.24"),
                exit_price_target=Decimal("0.56"),
                ev_net_entry=Decimal("0.02"),
                ev_net_exit=Decimal("-0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo"],
                    fee_cost=Decimal("0"),
                    fill_penalty=Decimal("0.01"),
                    stale_penalty=Decimal("0"),
                    entry_price_assumption=Decimal("0.24"),
                    exit_price_assumption=Decimal("0.55"),
                ),
            )
        ],
        forecast_snapshot=_forecast_snapshot("forecast-paused-entry", "london", "21").model_copy(
            update={
                "official_observation_trading_ok": False,
                "official_observation_trading_reason": "official_observation_stale_after_first_point",
            }
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.CANCEL
    assert result.execution_intents[0].order_id == "entry-paused"
    assert result.execution_intents[0].reason == "official_observation_stale_after_first_point"
    assert ledger.positions["token-paused-entry"].exit_required is False


def test_temperature_inventory_maintenance_does_not_force_exit_for_non_stale_observation_pause() -> None:
    now = datetime.now(UTC)
    event = _no_event("event-paused-non-stale", "token-paused-non-stale", "london")
    ledger = PaperExecutionLedger(
        open_orders={
            "entry-paused-non-stale": TemperatureOrder(
                order_id="entry-paused-non-stale",
                token_id="token-paused-non-stale",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="candidate-paused-non-stale",
                price=Decimal("0.24"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-paused-non-stale": PositionThesis(
                position_id="pos-paused-non-stale",
                token_id="token-paused-non-stale",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.40"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.24"),
                current_price=Decimal("0.24"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-paused-non-stale",
                token_id="token-paused-non-stale",
                bucket_probability=Decimal("0.40"),
                fair_value=Decimal("0.40"),
                entry_price_target=Decimal("0.24"),
                exit_price_target=Decimal("0.56"),
                ev_net_entry=Decimal("0.02"),
                ev_net_exit=Decimal("-0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo"],
                    fee_cost=Decimal("0"),
                    fill_penalty=Decimal("0.01"),
                    stale_penalty=Decimal("0"),
                    entry_price_assumption=Decimal("0.24"),
                    exit_price_assumption=Decimal("0.55"),
                ),
            )
        ],
        forecast_snapshot=_forecast_snapshot("forecast-paused-non-stale", "london", "21").model_copy(
            update={
                "official_observation_trading_ok": False,
                "official_observation_trading_reason": "official_observation_missing_latest_timestamp",
            }
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(result.execution_intents) == 2
    assert result.execution_intents[0].action is ExecutionIntentAction.CANCEL
    assert result.execution_intents[0].order_id == "entry-paused-non-stale"
    assert result.execution_intents[0].reason == "official_observation_missing_latest_timestamp"
    assert result.execution_intents[1].action is ExecutionIntentAction.HOLD
    assert result.execution_intents[1].position_id == "pos-paused-non-stale"
    assert result.execution_intents[1].reason == "ordinary_inventory_below_exit_threshold"


def test_temperature_inventory_maintenance_cancels_open_entry_when_required_exit_is_active() -> None:
    now = datetime.now(UTC)
    event = _event("event-required-exit-with-entry", "token-required-exit", "london")
    ledger = PaperExecutionLedger(
        open_orders={
            "entry-required-exit": TemperatureOrder(
                order_id="entry-required-exit",
                token_id="token-required-exit",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="candidate-required-exit",
                price=Decimal("0.23"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                repricing_count=3,
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-required-exit": PositionThesis(
                position_id="pos-required-exit",
                token_id="token-required-exit",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.40"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.23"),
                current_price=Decimal("0.23"),
                open_size=Decimal("15"),
                exit_required=True,
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-required-exit",
                token_id="token-required-exit",
                bucket_probability=Decimal("0.40"),
                fair_value=Decimal("0.40"),
                entry_price_target=Decimal("0.24"),
                exit_price_target=Decimal("0.56"),
                ev_net_entry=Decimal("0.02"),
                ev_net_exit=Decimal("-0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo"],
                    fee_cost=Decimal("0"),
                    fill_penalty=Decimal("0.01"),
                    stale_penalty=Decimal("0"),
                    entry_price_assumption=Decimal("0.23"),
                    exit_price_assumption=Decimal("0.55"),
                ),
            )
        ],
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 2
    assert result.execution_intents[0].action is ExecutionIntentAction.CANCEL
    assert result.execution_intents[0].order_id == "entry-required-exit"
    assert result.execution_intents[0].reason == "required_exit"
    assert result.execution_intents[1].action is ExecutionIntentAction.EXIT
    assert result.execution_intents[1].position_id == "pos-required-exit"
    assert result.execution_intents[1].reason == "required_exit"
    assert result.execution_intents[1].price == Decimal("0.20")


def test_temperature_inventory_maintenance_does_not_require_exit_when_observed_bucket_is_adjacent_f_range() -> None:
    now = datetime(2026, 4, 4, 18, 0, tzinfo=UTC)  # 14:00 America/New_York
    event = TemperatureMarketEvent(
        market_event_id="event-f-range-stop",
        city_key="nyc",
        display_name="NYC",
        timezone="America/New_York",
        target_date=date(2026, 4, 4),
        event_id="evt-f-range-stop",
        event_slug="evt-f-range-stop",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/New_York",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KJFK",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-70-71",
                token_id="yes-token-70-71",
                yes_token_id="yes-token-70-71",
                no_token_id="no-token-70-71",
                condition_id="condition-70-71",
                raw_label="70-71F",
                bucket_label="70-71F",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("70"),
                upper_bound_ref=Decimal("71"),
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("22"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-72-73",
                token_id="yes-token-72-73",
                yes_token_id="yes-token-72-73",
                no_token_id="no-token-72-73",
                condition_id="condition-72-73",
                raw_label="72-73F",
                bucket_label="72-73F",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("72"),
                upper_bound_ref=Decimal("73"),
                lower_bound_c=Decimal("22"),
                upper_bound_c=Decimal("23"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-74-75",
                token_id="yes-token-74-75",
                yes_token_id="yes-token-74-75",
                no_token_id="no-token-74-75",
                condition_id="condition-74-75",
                raw_label="74-75F",
                bucket_label="74-75F",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("74"),
                upper_bound_ref=Decimal("75"),
                lower_bound_c=Decimal("23"),
                upper_bound_c=Decimal("24"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-74-75": PositionThesis(
                position_id="pos:no-token-74-75",
                token_id="no-token-74-75",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    forecast_snapshot = _forecast_snapshot(
        "forecast-f-range-stop",
        "nyc",
        "74",
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-f-range-stop",
            source_name="wunderground.com",
            status="success",
            target_date=event.target_date,
            fetched_at=now,
            reference_unit="F",
            latest_observed_temp_c=Decimal("22.2"),
            latest_observed_temp_ref=Decimal("72.0"),
            latest_observed_bucket_c=22,
        ),
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[],
        forecast_snapshot=forecast_snapshot,
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert result.execution_intents[0].token_id == "no-token-74-75"
    assert result.execution_intents[0].reason == "passive_exit"
    assert result.execution_intents[0].price == Decimal("0.99")
    assert ledger.positions["no-token-74-75"].exit_required is False


def test_temperature_inventory_maintenance_latches_required_exit_after_exact_bucket_hit() -> None:
    now = datetime(2026, 4, 15, 6, 5, tzinfo=UTC)  # 15:05 Asia/Seoul
    event = TemperatureMarketEvent(
        market_event_id="event-c-hit-stop",
        city_key="seoul",
        display_name="Seoul",
        timezone="Asia/Seoul",
        target_date=date(2026, 4, 15),
        event_id="evt-c-hit-stop",
        event_slug="evt-c-hit-stop",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Seoul",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="RKSI",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-19",
                token_id="yes-token-19",
                yes_token_id="yes-token-19",
                no_token_id="no-token-19",
                condition_id="condition-19",
                raw_label="19C",
                bucket_label="19C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("19"),
                upper_bound_c=Decimal("19"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-20",
                token_id="yes-token-20",
                yes_token_id="yes-token-20",
                no_token_id="no-token-20",
                condition_id="condition-20",
                raw_label="20C",
                bucket_label="20C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("20"),
                upper_bound_c=Decimal("20"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-21-high",
                token_id="yes-token-21-high",
                yes_token_id="yes-token-21-high",
                no_token_id="no-token-21-high",
                condition_id="condition-21-high",
                raw_label="21C or higher",
                bucket_label="21C or higher",
                bucket_shape=TemperatureBucketShape.OPEN_HIGH,
                lower_bound_c=Decimal("21"),
                best_bid=Decimal("0.91"),
                best_ask=Decimal("0.93"),
                no_best_bid=Decimal("0.07"),
                no_best_ask=Decimal("0.09"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-20": PositionThesis(
                position_id="pos:no-token-20",
                token_id="no-token-20",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    service = TemperatureInventoryMaintenanceService()

    hit_result = service.review_event(
        event=event,
        fair_values=[],
        forecast_snapshot=_forecast_snapshot(
            "forecast-c-hit-stop",
            "seoul",
            "20",
            official_observation=OfficialObservationSnapshot(
                observation_id="obs-c-hit-stop",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=now,
                reference_unit="C",
                observed_high_c=Decimal("20"),
                observed_high_ref=Decimal("68"),
                observed_high_bucket_c=20,
                latest_observed_temp_c=Decimal("20"),
                latest_observed_temp_ref=Decimal("68"),
                latest_observed_bucket_c=20,
                latest_observed_at=datetime(2026, 4, 15, 5, 0, tzinfo=UTC),
                peak_observed_at=datetime(2026, 4, 15, 5, 0, tzinfo=UTC),
            ),
            official_forecast=OfficialForecastSnapshot(
                forecast_id="official-forecast-c-hit-stop",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=now,
                predicted_high_c=Decimal("20"),
                predicted_high_ref=Decimal("20"),
                reference_unit="C",
                metadata={"predicted_peak_local_time": "14:00"},
            ),
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert ledger.positions["no-token-20"].exit_required is True
    assert len(hit_result.execution_intents) == 1
    assert hit_result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert hit_result.execution_intents[0].reason == "required_exit"
    assert hit_result.execution_intents[0].price == Decimal("0.94")

    locked_result = service.review_event(
        event=event,
        fair_values=[],
        forecast_snapshot=_forecast_snapshot(
            "forecast-c-hit-stop-locked",
            "seoul",
            "21",
            official_observation=OfficialObservationSnapshot(
                observation_id="obs-c-hit-stop-locked",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=now,
                reference_unit="C",
                observed_high_c=Decimal("21.111"),
                observed_high_ref=Decimal("70"),
                observed_high_bucket_c=21,
                latest_observed_temp_c=Decimal("21.111"),
                latest_observed_temp_ref=Decimal("70"),
                latest_observed_bucket_c=21,
            ),
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(locked_result.execution_intents) == 1
    assert locked_result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert locked_result.execution_intents[0].reason == "required_exit"
    assert locked_result.execution_intents[0].price == Decimal("0.94")


def test_temperature_inventory_maintenance_does_not_trigger_observed_stop_loss_before_local_eleven_am() -> None:
    now = datetime(2026, 4, 4, 2, 0, tzinfo=UTC)  # 10:00 Asia/Shanghai
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss-gated",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss-gated",
        event_slug="evt-observed-stop-loss-gated",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-17-gated",
                token_id="yes-token-17-gated",
                yes_token_id="yes-token-17-gated",
                no_token_id="no-token-17-gated",
                condition_id="condition-17-gated",
                raw_label="17C",
                bucket_label="17C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("17"),
                upper_bound_c=Decimal("17"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-18-gated",
                token_id="yes-token-18-gated",
                yes_token_id="yes-token-18-gated",
                no_token_id="no-token-18-gated",
                condition_id="condition-18-gated",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-18-gated": PositionThesis(
                position_id="pos:no-token-18-gated",
                token_id="no-token-18-gated",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[],
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-gated",
            "beijing",
            "18",
            official_observation=OfficialObservationSnapshot(
                observation_id="obs-observed-stop-loss-gated",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=now,
                reference_unit="C",
                latest_observed_temp_c=Decimal("17"),
                latest_observed_temp_ref=Decimal("62.6"),
                latest_observed_bucket_c=17,
            ),
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 0
    assert ledger.positions["no-token-18-gated"].exit_required is False


def test_temperature_inventory_maintenance_does_not_trigger_observed_stop_loss_at_configured_local_noon_when_only_adjacent() -> None:
    now = datetime(2026, 4, 4, 4, 5, tzinfo=UTC)  # 12:05 Asia/Shanghai
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss-noon",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss-noon",
        event_slug="evt-observed-stop-loss-noon",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-17-noon",
                token_id="yes-token-17-noon",
                yes_token_id="yes-token-17-noon",
                no_token_id="no-token-17-noon",
                condition_id="condition-17-noon",
                raw_label="17C",
                bucket_label="17C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("17"),
                upper_bound_c=Decimal("17"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-18-noon",
                token_id="yes-token-18-noon",
                yes_token_id="yes-token-18-noon",
                no_token_id="no-token-18-noon",
                condition_id="condition-18-noon",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-18-noon": PositionThesis(
                position_id="pos:no-token-18-noon",
                token_id="no-token-18-noon",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[],
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-noon",
            "beijing",
            "18",
            official_observation=OfficialObservationSnapshot(
                observation_id="obs-observed-stop-loss-noon",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=now,
                reference_unit="C",
                latest_observed_temp_c=Decimal("17"),
                latest_observed_temp_ref=Decimal("62.6"),
                latest_observed_bucket_c=17,
                observed_high_c=Decimal("17"),
                observed_high_ref=Decimal("62.6"),
                observed_high_bucket_c=17,
            ),
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=12)
        ),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert result.execution_intents[0].reason == "passive_exit"
    assert result.execution_intents[0].price == Decimal("0.99")
    assert ledger.positions["no-token-18-noon"].exit_required is False


def test_temperature_inventory_maintenance_waits_for_observed_peak_confirmation_then_exits_stalled_warming() -> None:
    before_fallback = datetime(2026, 4, 4, 4, 5, tzinfo=UTC)  # 12:05 Asia/Shanghai
    after_fallback = datetime(2026, 4, 4, 7, 5, tzinfo=UTC)  # 15:05 Asia/Shanghai
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss-stalled-warming",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss-stalled-warming",
        event_slug="evt-observed-stop-loss-stalled-warming",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-stalled-warming",
                token_id="yes-token-12-stalled-warming",
                yes_token_id="yes-token-12-stalled-warming",
                no_token_id="no-token-12-stalled-warming",
                condition_id="condition-12-stalled-warming",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-18-stalled-warming",
                token_id="yes-token-18-stalled-warming",
                yes_token_id="yes-token-18-stalled-warming",
                no_token_id="no-token-18-stalled-warming",
                condition_id="condition-18-stalled-warming",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    execution = TemperatureExecutionConfig(
        observed_bucket_stop_loss_start_local_time=time(hour=12)
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-observed-stop-loss-stalled-warming",
            token_id="no-token-12-stalled-warming",
            bucket_probability=Decimal("1"),
            fair_value=Decimal("1"),
            entry_price_target=Decimal("0.95"),
            exit_price_target=Decimal("0.95"),
            ev_net_entry=Decimal("0"),
            ev_net_exit=Decimal("-0.01"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0"),
                stale_penalty=Decimal("0"),
                entry_price_assumption=Decimal("0.95"),
                exit_price_assumption=Decimal("0.95"),
            ),
        )
    ]

    forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-stalled-warming",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=before_fallback,
        predicted_high_c=Decimal("18"),
        predicted_high_ref=Decimal("18"),
        reference_unit="C",
        metadata={"predicted_peak_local_time": "14:00"},
    )

    before_observation = OfficialObservationSnapshot(
        observation_id="obs-observed-stop-loss-stalled-warming-before",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=before_fallback,
        reference_unit="C",
        latest_observed_temp_c=Decimal("11"),
        latest_observed_temp_ref=Decimal("11"),
        latest_observed_bucket_c=11,
        latest_observed_at=before_fallback,
        observed_high_c=Decimal("12"),
        observed_high_ref=Decimal("12"),
        observed_high_bucket_c=12,
        peak_observed_at=datetime(2026, 4, 4, 3, 30, tzinfo=UTC),
    )
    before_ledger = PaperExecutionLedger(
        positions={
            "no-token-12-stalled-warming": PositionThesis(
                position_id="pos:no-token-12-stalled-warming",
                token_id="no-token-12-stalled-warming",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=before_fallback,
                updated_at=before_fallback,
            )
        }
    )
    before_result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=fair_values,
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-stalled-warming-before",
            "beijing",
            "18",
            official_observation=before_observation,
            official_forecast=forecast,
        ),
        ledger=before_ledger,
        execution=execution,
        now=before_fallback,
        configured_order_shares=Decimal("30"),
    )

    assert len(before_result.execution_intents) == 1
    assert before_result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert before_result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert before_ledger.positions["no-token-12-stalled-warming"].exit_required is False

    after_observation = OfficialObservationSnapshot(
        observation_id="obs-observed-stop-loss-stalled-warming-after",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        reference_unit="C",
        fetched_at=after_fallback,
        latest_observed_temp_c=Decimal("11"),
        latest_observed_temp_ref=Decimal("11"),
        latest_observed_bucket_c=11,
        latest_observed_at=after_fallback,
        observed_high_c=Decimal("12"),
        observed_high_ref=Decimal("12"),
        observed_high_bucket_c=12,
        peak_observed_at=datetime(2026, 4, 4, 5, 30, tzinfo=UTC),
    )
    after_ledger = PaperExecutionLedger(
        positions={
            "no-token-12-stalled-warming": PositionThesis(
                position_id="pos:no-token-12-stalled-warming",
                token_id="no-token-12-stalled-warming",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=before_fallback,
                updated_at=after_fallback,
            )
        }
    )
    after_result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=fair_values,
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-stalled-warming-after",
            "beijing",
            "18",
            official_observation=after_observation,
            official_forecast=forecast,
        ),
        ledger=after_ledger,
        execution=execution,
        now=after_fallback,
        configured_order_shares=Decimal("30"),
    )

    assert len(after_result.execution_intents) == 1
    assert after_result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert after_result.execution_intents[0].reason == "required_exit"
    assert after_result.execution_intents[0].price == Decimal("0.94")
    assert after_ledger.positions["no-token-12-stalled-warming"].exit_required is True


def test_temperature_inventory_maintenance_holds_buenos_aires_warming_through_before_fallback() -> None:
    now = datetime(2026, 4, 4, 16, 33, tzinfo=UTC)  # 13:33 Buenos Aires
    event = _exact_no_event(
        "buenos-aires-warming-through",
        city_key="buenos aires",
        timezone="America/Argentina/Buenos_Aires",
        target_date=date(2026, 4, 4),
        buckets=[21, 22],
    )
    token_id = "no-token-21-buenos-aires-warming-through"
    observation = OfficialObservationSnapshot(
        observation_id="obs-buenos-aires-warming-through",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        reference_unit="C",
        latest_observed_temp_c=Decimal("21"),
        latest_observed_temp_ref=Decimal("21"),
        latest_observed_bucket_c=21,
        latest_observed_at=now,
        observed_high_c=Decimal("21"),
        observed_high_ref=Decimal("21"),
        observed_high_bucket_c=21,
        peak_observed_at=now,
    )
    forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-buenos-aires-warming-through",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        predicted_high_c=Decimal("22"),
        predicted_high_ref=Decimal("22"),
        reference_unit="C",
    )
    ledger = PaperExecutionLedger(
        positions={token_id: _buy_no_position(token_id, now=now)}
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            _buy_no_exit_fair_value(
                token_id,
                pricing_id="pricing-buenos-aires-warming-through",
            )
        ],
        forecast_snapshot=_forecast_snapshot(
            "forecast-buenos-aires-warming-through",
            "buenos aires",
            "22",
            official_observation=observation,
            official_forecast=forecast,
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=11)
        ),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert ledger.positions[token_id].exit_required is False


def test_temperature_inventory_maintenance_uses_clouds_to_adjust_stalled_warming_confirmation() -> None:
    now = datetime(2026, 4, 4, 8, 10, tzinfo=UTC)  # 16:10 Asia/Shanghai
    event = _exact_no_event(
        "cloud-adjusted-warming-stall",
        city_key="beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        buckets=[16, 18],
    )
    token_id = "no-token-16-cloud-adjusted-warming-stall"
    forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-cloud-adjusted-warming-stall",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        predicted_high_c=Decimal("18"),
        predicted_high_ref=Decimal("18"),
        reference_unit="C",
        metadata={"predicted_peak_local_time": "15:00"},
    )
    clear_observation = OfficialObservationSnapshot(
        observation_id="obs-clear-cloud-adjusted-warming-stall",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        reference_unit="C",
        latest_observed_temp_c=Decimal("16"),
        latest_observed_temp_ref=Decimal("16"),
        latest_observed_bucket_c=16,
        latest_observed_at=datetime(2026, 4, 4, 7, 20, tzinfo=UTC),
        observed_high_c=Decimal("16"),
        observed_high_ref=Decimal("16"),
        observed_high_bucket_c=16,
        minutes_since_peak=75,
        hourly_points=[
            _hourly_point(
                "2026-04-04T15:20:00+08:00",
                temp_c="16",
                cloud_cover_text="CAVOK",
                raw_report="METAR ZBAA 040810Z CAVOK",
            )
        ],
    )
    clear_ledger = PaperExecutionLedger(
        positions={token_id: _buy_no_position(token_id, now=now)}
    )

    clear_result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            _buy_no_exit_fair_value(
                token_id,
                pricing_id="pricing-clear-cloud-adjusted-warming-stall",
            )
        ],
        forecast_snapshot=_forecast_snapshot(
            "forecast-clear-cloud-adjusted-warming-stall",
            "beijing",
            "18",
            official_observation=clear_observation,
            official_forecast=forecast,
        ),
        ledger=clear_ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=11)
        ),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(clear_result.execution_intents) == 1
    assert clear_result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert clear_result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert clear_ledger.positions[token_id].exit_required is False

    blocked_observation = clear_observation.model_copy(
        update={
            "observation_id": "obs-blocked-cloud-adjusted-warming-stall",
            "minutes_since_peak": 50,
            "hourly_points": [
                _hourly_point(
                    "2026-04-04T15:20:00+08:00",
                    temp_c="16",
                    cloud_cover_text="BKN010",
                    cloud_base_ft=1000,
                    raw_report="METAR ZBAA 040810Z 09008KT 5000 RA BKN010",
                )
            ],
        }
    )
    blocked_ledger = PaperExecutionLedger(
        positions={token_id: _buy_no_position(token_id, now=now)}
    )
    blocked_result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            _buy_no_exit_fair_value(
                token_id,
                pricing_id="pricing-blocked-cloud-adjusted-warming-stall",
            )
        ],
        forecast_snapshot=_forecast_snapshot(
            "forecast-blocked-cloud-adjusted-warming-stall",
            "beijing",
            "18",
            official_observation=blocked_observation,
            official_forecast=forecast,
        ),
        ledger=blocked_ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=11)
        ),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(blocked_result.execution_intents) == 1
    assert blocked_result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert blocked_result.execution_intents[0].reason == "required_exit"
    assert blocked_result.execution_intents[0].price == Decimal("0.94")
    assert blocked_ledger.positions[token_id].exit_required is True


def test_temperature_inventory_maintenance_uses_predicted_peak_window_before_stop_loss() -> None:
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss-peak-window",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss-peak-window",
        event_slug="evt-observed-stop-loss-peak-window",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-peak-window",
                token_id="yes-token-12-peak-window",
                yes_token_id="yes-token-12-peak-window",
                no_token_id="no-token-12-peak-window",
                condition_id="condition-12-peak-window",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-13-peak-window",
                token_id="yes-token-13-peak-window",
                yes_token_id="yes-token-13-peak-window",
                no_token_id="no-token-13-peak-window",
                condition_id="condition-13-peak-window",
                raw_label="13C",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    observation_time = datetime(2026, 4, 4, 5, 35, tzinfo=UTC)  # 13:35 Asia/Shanghai
    forecast_observation = OfficialObservationSnapshot(
        observation_id="obs-observed-stop-loss-peak-window",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=observation_time,
        reference_unit="C",
        latest_observed_temp_c=Decimal("12"),
        latest_observed_temp_ref=Decimal("12"),
        latest_observed_bucket_c=12,
        latest_observed_at=observation_time,
        observed_high_c=Decimal("12"),
        observed_high_ref=Decimal("12"),
        observed_high_bucket_c=12,
        peak_observed_at=observation_time,
    )
    near_forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-peak-window",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=observation_time,
        predicted_high_c=Decimal("13"),
        predicted_high_ref=Decimal("13"),
        reference_unit="C",
        metadata={"predicted_peak_local_time": "15:00"},
    )
    provider_peak = ProviderForecast(
        provider_forecast_id="pf-peak-window",
        provider_id="open_meteo",
        provider_kind=ProviderKind.PRIMARY,
        provider_name="Open-Meteo",
        status=ProviderStatus.SUCCESS,
        lifecycle_state=ForecastLifecycleState.NORMALIZED,
        provider_timestamp=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
        high_c=Decimal("13"),
        hourly_points=[
            _hourly_point("2026-04-04T12:00:00+08:00", temp_c="11"),
            _hourly_point("2026-04-04T14:00:00+08:00", temp_c="12"),
            _hourly_point("2026-04-04T18:00:00+08:00", temp_c="13"),
        ],
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-observed-stop-loss-peak-window",
            token_id="no-token-12-peak-window",
            bucket_probability=Decimal("1"),
            fair_value=Decimal("1"),
            entry_price_target=Decimal("0.95"),
            exit_price_target=Decimal("0.95"),
            ev_net_entry=Decimal("0"),
            ev_net_exit=Decimal("-0.01"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0"),
                stale_penalty=Decimal("0"),
                entry_price_assumption=Decimal("0.95"),
                exit_price_assumption=Decimal("0.95"),
            ),
        )
    ]
    execution = TemperatureExecutionConfig(
        observed_bucket_stop_loss_start_local_time=time(hour=12)
    )
    before_window_ledger = PaperExecutionLedger(
        positions={
            "no-token-12-peak-window": PositionThesis(
                position_id="pos:no-token-12-peak-window",
                token_id="no-token-12-peak-window",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=datetime(2026, 4, 4, 3, 5, tzinfo=UTC),
                updated_at=datetime(2026, 4, 4, 3, 5, tzinfo=UTC),
            )
        }
    )

    before_window_result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=fair_values,
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-peak-window-before",
            "beijing",
            "13",
            official_observation=forecast_observation,
            official_forecast=near_forecast,
            providers=[provider_peak],
        ),
        ledger=before_window_ledger,
        execution=execution,
        now=datetime(2026, 4, 4, 4, 30, tzinfo=UTC),  # 12:30 Asia/Shanghai
        configured_order_shares=Decimal("30"),
    )

    assert len(before_window_result.execution_intents) == 1
    assert before_window_result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert before_window_result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert before_window_ledger.positions["no-token-12-peak-window"].exit_required is False

    after_window_ledger = PaperExecutionLedger(
        positions={
            "no-token-12-peak-window": PositionThesis(
                position_id="pos:no-token-12-peak-window",
                token_id="no-token-12-peak-window",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=observation_time,
                updated_at=observation_time,
            )
        }
    )

    after_window_result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=fair_values,
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-peak-window-after",
            "beijing",
            "13",
            official_observation=forecast_observation,
            official_forecast=near_forecast,
            providers=[provider_peak],
        ),
        ledger=after_window_ledger,
        execution=execution,
        now=datetime(2026, 4, 4, 6, 40, tzinfo=UTC),  # 14:40 Asia/Shanghai
        configured_order_shares=Decimal("30"),
    )

    assert len(after_window_result.execution_intents) == 1
    assert after_window_result.execution_intents[0].action is ExecutionIntentAction.EXIT
    assert after_window_result.execution_intents[0].reason == "required_exit"
    assert after_window_result.execution_intents[0].price == Decimal("0.94")
    assert after_window_ledger.positions["no-token-12-peak-window"].exit_required is True


def test_temperature_inventory_maintenance_ignores_observed_peak_before_predicted_peak_window() -> None:
    now = datetime(2026, 4, 4, 5, 30, tzinfo=UTC)  # 13:30 Asia/Shanghai
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss-reached-predicted-high",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss-reached-predicted-high",
        event_slug="evt-observed-stop-loss-reached-predicted-high",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-reached-predicted-high",
                token_id="yes-token-12-reached-predicted-high",
                yes_token_id="yes-token-12-reached-predicted-high",
                no_token_id="no-token-12-reached-predicted-high",
                condition_id="condition-12-reached-predicted-high",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-13-reached-predicted-high",
                token_id="yes-token-13-reached-predicted-high",
                yes_token_id="yes-token-13-reached-predicted-high",
                no_token_id="no-token-13-reached-predicted-high",
                condition_id="condition-13-reached-predicted-high",
                raw_label="13C",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-13-reached-predicted-high": PositionThesis(
                position_id="pos:no-token-13-reached-predicted-high",
                token_id="no-token-13-reached-predicted-high",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    forecast_observation = OfficialObservationSnapshot(
        observation_id="obs-observed-stop-loss-reached-predicted-high",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        reference_unit="C",
        latest_observed_temp_c=Decimal("12"),
        latest_observed_temp_ref=Decimal("12"),
        latest_observed_bucket_c=12,
        latest_observed_at=now,
        observed_high_c=Decimal("13"),
        observed_high_ref=Decimal("13"),
        observed_high_bucket_c=13,
        peak_observed_at=datetime(2026, 4, 4, 3, 30, tzinfo=UTC),
    )
    near_forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-reached-predicted-high",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        predicted_high_c=Decimal("13"),
        predicted_high_ref=Decimal("13"),
        reference_unit="C",
        metadata={"predicted_peak_local_time": "15:00"},
    )
    provider_peak = ProviderForecast(
        provider_forecast_id="pf-reached-predicted-high",
        provider_id="open_meteo",
        provider_kind=ProviderKind.PRIMARY,
        provider_name="Open-Meteo",
        status=ProviderStatus.SUCCESS,
        lifecycle_state=ForecastLifecycleState.NORMALIZED,
        provider_timestamp=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
        high_c=Decimal("13"),
        hourly_points=[
            _hourly_point("2026-04-04T12:00:00+08:00", temp_c="11"),
            _hourly_point("2026-04-04T14:00:00+08:00", temp_c="12"),
            _hourly_point("2026-04-04T15:00:00+08:00", temp_c="13"),
        ],
    )
    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-reached-predicted-high",
                token_id="no-token-13-reached-predicted-high",
                bucket_probability=Decimal("1"),
                fair_value=Decimal("1"),
                entry_price_target=Decimal("0.95"),
                exit_price_target=Decimal("0.95"),
                ev_net_entry=Decimal("0"),
                ev_net_exit=Decimal("-0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo"],
                    fee_cost=Decimal("0"),
                    fill_penalty=Decimal("0"),
                    stale_penalty=Decimal("0"),
                    entry_price_assumption=Decimal("0.95"),
                    exit_price_assumption=Decimal("0.95"),
                ),
            )
        ],
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-reached-predicted-high",
            "beijing",
            "13",
            official_observation=forecast_observation,
            official_forecast=near_forecast,
            providers=[provider_peak],
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=8)
        ),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert ledger.positions["no-token-13-reached-predicted-high"].exit_required is False


def test_temperature_inventory_maintenance_ignores_midnight_peak_before_predicted_peak_window() -> None:
    now = datetime(2026, 5, 3, 4, 31, tzinfo=UTC)  # 12:31 Asia/Shanghai
    event = _exact_no_event(
        "shanghai-midnight-peak-window",
        city_key="shanghai",
        timezone="Asia/Shanghai",
        target_date=date(2026, 5, 3),
        buckets=[20, 22],
    )
    token_id = "no-token-20-shanghai-midnight-peak-window"
    ledger = PaperExecutionLedger(
        positions={token_id: _buy_no_position(token_id, now=now)}
    )
    observation = OfficialObservationSnapshot(
        observation_id="obs-shanghai-midnight-peak-window",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        reference_unit="C",
        latest_observed_temp_c=Decimal("20"),
        latest_observed_temp_ref=Decimal("20"),
        latest_observed_bucket_c=20,
        latest_observed_at=datetime(2026, 5, 3, 4, 0, tzinfo=UTC),
        observed_high_c=Decimal("20"),
        observed_high_ref=Decimal("20"),
        observed_high_bucket_c=20,
        peak_observed_at=datetime(2026, 5, 2, 16, 30, tzinfo=UTC),
        minutes_since_peak=721,
    )
    forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-shanghai-midnight-peak-window",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        predicted_high_c=Decimal("22"),
        predicted_high_ref=Decimal("22"),
        reference_unit="C",
        metadata={"predicted_peak_local_time": "14:00"},
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[_buy_no_exit_fair_value(token_id, pricing_id="pricing-shanghai")],
        forecast_snapshot=_forecast_snapshot(
            "forecast-shanghai-midnight-peak-window",
            "shanghai",
            "22",
            official_observation=observation,
            official_forecast=forecast,
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=11)
        ),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert ledger.positions[token_id].exit_required is False


def test_temperature_inventory_maintenance_requires_official_peak_window_for_observed_stop_loss() -> None:
    now = datetime(2026, 4, 4, 7, 5, tzinfo=UTC)  # 15:05 Asia/Shanghai
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss-stale-peak-window",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss-stale-peak-window",
        event_slug="evt-observed-stop-loss-stale-peak-window",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-stale-peak-window",
                token_id="yes-token-12-stale-peak-window",
                yes_token_id="yes-token-12-stale-peak-window",
                no_token_id="no-token-12-stale-peak-window",
                condition_id="condition-12-stale-peak-window",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-13-stale-peak-window",
                token_id="yes-token-13-stale-peak-window",
                yes_token_id="yes-token-13-stale-peak-window",
                no_token_id="no-token-13-stale-peak-window",
                condition_id="condition-13-stale-peak-window",
                raw_label="13C",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-13-stale-peak-window": PositionThesis(
                position_id="pos:no-token-13-stale-peak-window",
                token_id="no-token-13-stale-peak-window",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    forecast_observation = OfficialObservationSnapshot(
        observation_id="obs-observed-stop-loss-stale-peak-window",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        reference_unit="C",
        latest_observed_temp_c=Decimal("13"),
        latest_observed_temp_ref=Decimal("13"),
        latest_observed_bucket_c=13,
        observed_high_c=Decimal("13"),
        observed_high_ref=Decimal("13"),
        observed_high_bucket_c=13,
    )
    near_forecast = OfficialForecastSnapshot(
        forecast_id="official-forecast-stale-peak-window",
        source_name="wunderground.com",
        status="success",
        target_date=event.target_date,
        fetched_at=now,
        predicted_high_c=Decimal("13"),
        predicted_high_ref=Decimal("13"),
        reference_unit="C",
    )
    provider_peak = ProviderForecast(
        provider_forecast_id="pf-ignored-peak-window",
        provider_id="open_meteo",
        provider_kind=ProviderKind.PRIMARY,
        provider_name="Open-Meteo",
        status=ProviderStatus.SUCCESS,
        lifecycle_state=ForecastLifecycleState.NORMALIZED,
        provider_timestamp=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 4, 4, 0, 0, tzinfo=UTC),
        high_c=Decimal("13"),
        hourly_points=[
            _hourly_point("2026-04-04T12:00:00+08:00", temp_c="11"),
            _hourly_point("2026-04-04T14:00:00+08:00", temp_c="12"),
            _hourly_point("2026-04-04T18:00:00+08:00", temp_c="13"),
        ],
    )
    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-stale-peak-window",
                token_id="no-token-13-stale-peak-window",
                bucket_probability=Decimal("1"),
                fair_value=Decimal("1"),
                entry_price_target=Decimal("0.95"),
                exit_price_target=Decimal("0.95"),
                ev_net_entry=Decimal("0"),
                ev_net_exit=Decimal("-0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo"],
                    fee_cost=Decimal("0"),
                    fill_penalty=Decimal("0"),
                    stale_penalty=Decimal("0"),
                    entry_price_assumption=Decimal("0.95"),
                    exit_price_assumption=Decimal("0.95"),
                ),
            )
        ],
        forecast_snapshot=_forecast_snapshot(
            "forecast-observed-stop-loss-stale-peak-window",
            "beijing",
            "13",
            official_observation=forecast_observation,
            official_forecast=near_forecast,
            providers=[provider_peak],
        ),
        ledger=ledger,
        execution=TemperatureExecutionConfig(
            observed_bucket_stop_loss_start_local_time=time(hour=11)
        ),
        now=now,
        configured_order_shares=Decimal("30"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.HOLD
    assert result.execution_intents[0].reason == "ordinary_inventory_below_exit_threshold"
    assert ledger.positions["no-token-13-stale-peak-window"].exit_required is False


def test_temperature_inventory_maintenance_cancels_entry_when_fair_value_disappears() -> None:
    now = datetime.now(UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-no-entry-inflight",
        city_key="toronto",
        display_name="Toronto",
        timezone="America/Toronto",
        target_date=date(2026, 4, 4),
        event_id="evt-no-entry-inflight",
        event_slug="evt-no-entry-inflight",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Toronto",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="CYYZ",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-31",
                token_id="yes-token-31",
                yes_token_id="yes-token-31",
                no_token_id="no-token-31",
                condition_id="condition-31",
                raw_label="31C",
                bucket_label="31C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("31"),
                upper_bound_c=Decimal("31"),
                best_bid=Decimal("0.02"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.93"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "order-no-token-31": TemperatureOrder(
                order_id="order-no-token-31",
                token_id="no-token-31",
                side=Side.BUY,
                status=TemperatureOrderState.PARTIAL_FILL,
                candidate_id="cand-no-token-31",
                rationale="buy_no_same_day_band_entry",
                price=Decimal("0.94"),
                original_size=Decimal("15"),
                open_size=Decimal("5"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "no-token-31": PositionThesis(
                position_id="pos:no-token-31",
                token_id="no-token-31",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.94"),
                current_price=Decimal("0.94"),
                open_size=Decimal("10"),
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=[],
        ledger=ledger,
        execution=TemperatureExecutionConfig(buy_no=True),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.CANCEL
    assert result.execution_intents[0].token_id == "no-token-31"
    assert result.execution_intents[0].reason == "thesis_broken"


def test_temperature_inventory_maintenance_cancels_entry_when_no_book_ask_disappears() -> None:
    now = datetime.now(UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-no-empty-book",
        city_key="toronto",
        display_name="Toronto",
        timezone="America/Toronto",
        target_date=date(2026, 4, 4),
        event_id="evt-no-empty-book",
        event_slug="evt-no-empty-book",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Toronto",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="CYYZ",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-31",
                token_id="yes-token-31",
                yes_token_id="yes-token-31",
                no_token_id="no-token-31",
                condition_id="condition-31",
                raw_label="31C",
                bucket_label="31C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("31"),
                upper_bound_c=Decimal("31"),
                best_bid=Decimal("0.02"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.93"),
                no_best_ask=None,
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "order-no-token-31": TemperatureOrder(
                order_id="order-no-token-31",
                token_id="no-token-31",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-no-token-31",
                rationale="buy_no_same_day_new_high_breakout_entry",
                price=Decimal("0.94"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-no-token-31",
            token_id="no-token-31",
            bucket_probability=Decimal("1"),
            fair_value=Decimal("1"),
            entry_price_target=Decimal("0.94"),
            exit_price_target=Decimal("0.98"),
            ev_net_entry=Decimal("0.04"),
            ev_net_exit=Decimal("1"),
            explanation=PricingExplanation(
                provider_ids=[],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0"),
                stale_penalty=Decimal("0"),
                formula_version="buy_no_breakout_v1",
                entry_price_assumption=Decimal("0.94"),
                exit_price_assumption=Decimal("0.99"),
            ),
        )
    ]

    result = TemperatureInventoryMaintenanceService().review_event(
        event=event,
        fair_values=fair_values,
        ledger=ledger,
        execution=TemperatureExecutionConfig(buy_no=True),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action is ExecutionIntentAction.CANCEL
    assert result.execution_intents[0].token_id == "no-token-31"
    assert result.execution_intents[0].reason == "invalid_book"


class _FakeRuntime:
    def run_entry_cycle(self, **kwargs):
        event = kwargs["event"]
        distribution = kwargs["distribution"]
        forecast_snapshot = kwargs["forecast_snapshot"]
        now = kwargs["now"]
        run = kwargs["run"]
        return (
            TemperatureEntryCycleResult(
                risk_batch=RiskEvaluationBatch(),
            ),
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
                mode=TemperatureRuntimeMode.PAPER,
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


class _MaintenanceOnlyRuntime:
    def __init__(
        self,
        *,
        candidate_decision_reason: str = "same_day_prediction_outside_range_no",
        intent_reason: str = "buy_no_same_day_band_entry",
        intent_size: Decimal = Decimal("5"),
    ) -> None:
        self._candidate_decision_reason = candidate_decision_reason
        self._intent_reason = intent_reason
        self._intent_size = intent_size

    def run_entry_cycle(self, **kwargs):
        event = kwargs["event"]
        distribution = kwargs["distribution"]
        forecast_snapshot = kwargs["forecast_snapshot"]
        now = kwargs["now"]
        run = kwargs["run"]
        bucket = event.buckets[0]
        fair_value = BucketFairValue(
            pricing_id=f"pricing:{bucket.token_id}",
            token_id=bucket.token_id,
            bucket_probability=Decimal("0.65"),
            fair_value=Decimal("0.65"),
            entry_price_target=Decimal("0.23"),
            exit_price_target=Decimal("0.45"),
            ev_net_entry=Decimal("0.05"),
            ev_net_exit=Decimal("-0.01"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0.01"),
                stale_penalty=Decimal("0"),
                entry_price_assumption=Decimal("0.21"),
                exit_price_assumption=Decimal("0.23"),
            ),
        )
        candidate = TradeCandidate(
            candidate_id="cand-maintenance-only",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.21"),
            edge=Decimal("0.44"),
            ev_net=fair_value.ev_net_entry,
            forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
            risk_status=CandidateRiskStatus.APPROVED,
            state=CandidateState.RISK_APPROVED,
            decision_reason=self._candidate_decision_reason,
        )
        approved = RiskApprovedCandidate(
            envelope=CandidateEnvelope(
                candidate=candidate,
                event=event,
                bucket=bucket.as_no_bucket(),
                fair_value=fair_value.model_copy(update={"token_id": bucket.no_token_id}),
                bucket_index=0,
                bucket_width_c=1,
                expected_entry_price=Decimal("0.79"),
            ),
            decision=RiskDecision(
                candidate_id=candidate.candidate_id,
                token_id=bucket.no_token_id,
                approved=True,
                reason="risk_approved",
                proposed_price=Decimal("0.79"),
                proposed_size=self._intent_size,
                reserved_notional_usd=Decimal("0.79") * self._intent_size,
                decided_at=now,
            ),
        )
        return (
            TemperatureEntryCycleResult(
                fair_values=[fair_value],
                risk_batch=RiskEvaluationBatch(approved=[approved]),
                execution_intents=[
                    ExecutionIntent(
                        intent_id="cand-maintenance-only:create",
                        action=ExecutionIntentAction.CREATE,
                        token_id=bucket.no_token_id,
                        side=Side.BUY,
                        candidate_id=candidate.candidate_id,
                        price=Decimal("0.79"),
                        size=self._intent_size,
                        reason=self._intent_reason,
                        created_at=now,
                    )
                ],
            ),
            PricingSnapshot(
                snapshot_id=f"pricing:{event.market_event_id}",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                distribution_id=distribution.distribution_id,
                fair_values=[fair_value],
                created_at=now,
            ),
            CycleSummaryRecord(
                summary_id=f"summary:{event.market_event_id}",
                run_id=run.run_id,
                mode=TemperatureRuntimeMode.PAPER,
                city_key=event.city_key,
                target_date=event.target_date,
                market_event_id=event.market_event_id,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                distribution_id=distribution.distribution_id,
                fair_value_count=1,
                candidate_count=1,
                risk_approved_count=1,
                intent_count=1,
                alpha_status=TemperatureAlphaStatus.DISABLED,
                created_at=now,
            ),
        )


class _RecordingExecutionBackend:
    def __init__(self) -> None:
        self.seen_fair_value_tokens: set[str] = set()
        self.seen_actions: list[str] = []
        self.seen_intents: list[ExecutionIntent] = []
        self.seen_ledger: PaperExecutionLedger | None = None

    def execute_batch(
        self,
        *,
        intents,
        buckets_by_token,
        fair_values_by_token,
        distribution_id,
        now,
        ledger,
        journal_store,
    ):
        del buckets_by_token, distribution_id, now, journal_store
        self.seen_fair_value_tokens = set(fair_values_by_token)
        self.seen_intents = [intent.model_copy(deep=True) for intent in intents]
        self.seen_actions = [intent.action.value for intent in intents]
        self.seen_ledger = ledger.model_copy(deep=True)
        return PaperExecutionBatchResult(
            ledger=ledger.model_copy(deep=True),
            intent_results=[PaperExecutionIntentResult(intent=intent) for intent in intents],
        )


class _ExposureRecordingRuntime(_FakeRuntime):
    def __init__(self) -> None:
        self.seen_exposures: list[TemperatureExposureSnapshot] = []

    def run_entry_cycle(self, **kwargs):
        self.seen_exposures.append(kwargs["exposure"].model_copy(deep=True))
        return super().run_entry_cycle(**kwargs)


class _HoldMaintenanceService:
    def review_event(self, *, event, now, **kwargs):
        del kwargs
        return TemperatureMaintenanceCycleResult(
            execution_intents=[
                ExecutionIntent(
                    intent_id=f"{event.market_event_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=event.buckets[0].token_id,
                    candidate_id=f"{event.market_event_id}:hold",
                    reason="exposure_refresh",
                    created_at=now,
                )
            ]
        )


class _ExitMaintenanceService:
    def review_event(self, *, event, now, **kwargs):
        del kwargs
        token_id = event.buckets[0].no_token_id or event.buckets[0].token_id
        return TemperatureMaintenanceCycleResult(
            execution_intents=[
                ExecutionIntent(
                    intent_id=f"{event.market_event_id}:exit",
                    action=ExecutionIntentAction.EXIT,
                    token_id=token_id,
                    side=Side.SELL,
                    position_id=f"pos:{token_id}",
                    price=Decimal("0.99"),
                    size=Decimal("20"),
                    reason="passive_exit",
                    created_at=now,
                )
            ]
        )


class _RestingExitMaintenanceService:
    def __init__(self, *, order_id: str = "exit-resting") -> None:
        self._order_id = order_id

    def review_event(self, *, event, now, **kwargs):
        del kwargs
        token_id = event.buckets[0].no_token_id or event.buckets[0].token_id
        return TemperatureMaintenanceCycleResult(
            execution_intents=[
                ExecutionIntent(
                    intent_id=f"{self._order_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=token_id,
                    order_id=self._order_id,
                    position_id=f"pos:{token_id}",
                    reason="quote_aligned_with_book",
                    created_at=now,
                )
            ]
        )


class _CaptureMaintenanceService:
    def __init__(self) -> None:
        self.seen_configured_order_shares: Decimal | None = None

    def review_event(self, *, event, now, **kwargs):
        del event, now
        self.seen_configured_order_shares = kwargs.get("configured_order_shares")
        return TemperatureMaintenanceCycleResult()


class _PassthroughExecutionBackend:
    def execute_batch(
        self,
        *,
        intents,
        buckets_by_token,
        fair_values_by_token,
        distribution_id,
        now,
        ledger,
        journal_store,
    ):
        del buckets_by_token, fair_values_by_token, distribution_id, now, journal_store
        return PaperExecutionBatchResult(
            ledger=ledger.model_copy(deep=True),
            intent_results=[PaperExecutionIntentResult(intent=intent) for intent in intents],
        )


def test_temperature_scheduler_passes_supplemental_exit_fair_values_to_execution_backend() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_FakeRuntime(),
        execution_backend=backend,
        maintenance_service=TemperatureInventoryMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-no-exit",
        city_key="toronto",
        display_name="Toronto",
        timezone="America/Toronto",
        target_date=date(2026, 4, 4),
        event_id="evt-no-exit",
        event_slug="evt-no-exit",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Toronto",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="CYYZ",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-31",
                token_id="yes-token-31",
                yes_token_id="yes-token-31",
                no_token_id="no-token-31",
                condition_id="condition-31",
                raw_label="31C",
                bucket_label="31C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("31"),
                upper_bound_c=Decimal("31"),
                best_bid=Decimal("0.02"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-31": PositionThesis(
                position_id="pos:no-token-31",
                token_id="no-token-31",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-no-exit", "toronto", 31),
                forecast_snapshot=_forecast_snapshot("forecast-no-exit", "toronto", "31"),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=ledger,
    )

    assert "no-token-31" in backend.seen_fair_value_tokens
    assert ExecutionIntentAction.EXIT.value in backend.seen_actions


def test_temperature_scheduler_does_not_trigger_adjacent_bucket_stop_loss_from_observation() -> None:
    now = datetime(2026, 4, 4, 6, 0, tzinfo=UTC)  # 14:00 Asia/Shanghai
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_FakeRuntime(),
        execution_backend=backend,
        maintenance_service=TemperatureInventoryMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-observed-stop-loss",
        city_key="beijing",
        display_name="Beijing",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 4),
        event_id="evt-observed-stop-loss",
        event_slug="evt-observed-stop-loss",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZBAA",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-17",
                token_id="yes-token-17",
                yes_token_id="yes-token-17",
                no_token_id="no-token-17",
                condition_id="condition-17",
                raw_label="17C",
                bucket_label="17C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("17"),
                upper_bound_c=Decimal("17"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-18",
                token_id="yes-token-18",
                yes_token_id="yes-token-18",
                no_token_id="no-token-18",
                condition_id="condition-18",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-18": PositionThesis(
                position_id="pos:no-token-18",
                token_id="no-token-18",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.95"),
                current_price=Decimal("0.95"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    run = TemperatureRun(
        run_id="scheduler-observed-stop-loss-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-observed-stop-loss", "beijing", 18),
                forecast_snapshot=_forecast_snapshot(
                    "forecast-observed-stop-loss",
                    "beijing",
                    "18",
                    official_observation=OfficialObservationSnapshot(
                        observation_id="obs-observed-stop-loss",
                        source_name="wunderground.com",
                        status="success",
                        target_date=event.target_date,
                        fetched_at=now,
                        reference_unit="C",
                        latest_observed_temp_c=Decimal("17"),
                        latest_observed_temp_ref=Decimal("62.6"),
                        latest_observed_bucket_c=17,
                    ),
                ),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=ledger,
    )

    assert "no-token-18" in backend.seen_fair_value_tokens
    assert backend.seen_actions == ["exit"]
    assert len(backend.seen_intents) == 1
    assert backend.seen_intents[0].reason == "passive_exit"
    assert backend.seen_ledger is not None
    assert backend.seen_ledger.positions["no-token-18"].exit_required is False


def test_temperature_scheduler_preserves_inventory_for_events_outside_current_iteration() -> None:
    now = datetime.now(UTC)
    runtime = _ExposureRecordingRuntime()
    scheduler = TemperaturePaperScheduler(
        runtime=runtime,
        execution_backend=_PassthroughExecutionBackend(),
        maintenance_service=_HoldMaintenanceService(),
    )
    run = TemperatureRun(
        run_id="scheduler-exposure-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )
    ledger = PaperExecutionLedger(
        positions={
            "token-2": PositionThesis(
                position_id="pos:token-2",
                token_id="token-2",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.41"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.21"),
                current_price=Decimal("0.23"),
                open_size=Decimal("10"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event("event-1", "token-1", "london"),
                distribution=_distribution("dist-1", "london", 21),
                forecast_snapshot=_forecast_snapshot("forecast-1", "london", "21"),
            ),
            TemperaturePaperCycleInput(
                event=_event("event-2", "token-2", "manchester"),
                distribution=_distribution("dist-2", "manchester", 21),
                forecast_snapshot=_forecast_snapshot("forecast-2", "manchester", "21"),
            ),
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=ledger,
    )

    assert len(runtime.seen_exposures) == 2
    assert runtime.seen_exposures[0].open_position_token_ids == set()
    assert runtime.seen_exposures[1].open_position_token_ids == {"token-2"}


def test_temperature_scheduler_skips_entry_execution_for_maintenance_only_cycle_inputs() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(),
        execution_backend=backend,
        maintenance_service=TemperatureInventoryMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-only",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-only",
        event_slug="evt-maintenance-only",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-17",
                token_id="yes-token-17",
                yes_token_id="yes-token-17",
                no_token_id="no-token-17",
                condition_id="condition-17",
                raw_label="17C",
                bucket_label="17C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("17"),
                upper_bound_c=Decimal("17"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-only-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-only", "chicago", 17),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-only", "chicago", "17"),
                maintenance_only=True,
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=PaperExecutionLedger(),
    )

    assert batch.outputs[0].cycle_result.execution_intents[0].action is ExecutionIntentAction.CREATE
    assert batch.outputs[0].execution_result is None
    assert backend.seen_actions == []


def test_temperature_scheduler_executes_ordinary_buy_no_entries_during_maintenance_when_enabled() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(),
        execution_backend=backend,
        maintenance_service=TemperatureInventoryMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-ordinary",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-ordinary",
        event_slug="evt-maintenance-ordinary",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-18",
                token_id="yes-token-18",
                yes_token_id="yes-token-18",
                no_token_id="no-token-18",
                condition_id="condition-18",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-ordinary-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-ordinary", "chicago", 18),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-ordinary", "chicago", "18"),
                maintenance_only=True,
                allow_ordinary_buy_no_entry_during_maintenance=True,
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=PaperExecutionLedger(),
    )

    assert batch.outputs[0].execution_result is not None
    assert batch.outputs[0].cycle_result.execution_intents[0].reason == "buy_no_same_day_band_entry"
    assert backend.seen_actions == ["create"]


def test_temperature_scheduler_blocks_ordinary_buy_no_when_maintenance_is_exiting_same_token() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(
            candidate_decision_reason="same_day_prediction_outside_range_no",
            intent_reason="buy_no_same_day_band_entry",
        ),
        execution_backend=backend,
        maintenance_service=_ExitMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-exit-clash",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-exit-clash",
        event_slug="evt-maintenance-exit-clash",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-16",
                token_id="yes-token-16",
                yes_token_id="yes-token-16",
                no_token_id="no-token-16",
                condition_id="condition-16",
                raw_label="16C",
                bucket_label="16C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("16"),
                upper_bound_c=Decimal("16"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-exit-clash-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-exit-clash", "chicago", 16),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-exit-clash", "chicago", "16"),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=PaperExecutionLedger(),
    )

    assert batch.outputs[0].cycle_result.execution_intents[0].reason == "buy_no_same_day_band_entry"
    assert batch.outputs[0].execution_result is not None
    assert backend.seen_actions == ["exit"]


def test_temperature_scheduler_converts_ordinary_position_to_breakout_and_only_supplements_gap() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(
            candidate_decision_reason="official_new_high_invalidated_lower_exact_bucket",
            intent_reason="buy_no_same_day_new_high_breakout_entry",
            intent_size=Decimal("23"),
        ),
        execution_backend=backend,
        maintenance_service=_ExitMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-breakout-convert",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-breakout-convert",
        event_slug="evt-maintenance-breakout-convert",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-16",
                token_id="yes-token-16",
                yes_token_id="yes-token-16",
                no_token_id="no-token-16",
                condition_id="condition-16",
                raw_label="16C",
                bucket_label="16C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("16"),
                upper_bound_c=Decimal("16"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-breakout-convert-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-16": PositionThesis(
                position_id="pos:no-token-16",
                token_id="no-token-16",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.80"),
                current_price=Decimal("0.80"),
                open_size=Decimal("15"),
                ordinary_open_size=Decimal("15"),
                exit_required=True,
                created_at=now,
                updated_at=now,
            )
        }
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-breakout-convert", "chicago", 16),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-breakout-convert", "chicago", "16"),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15"), breakout_order_shares=Decimal("23")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=ledger,
    )

    assert batch.outputs[0].maintenance_result.execution_intents == []
    assert batch.outputs[0].execution_result is not None
    assert backend.seen_actions == ["create"]
    assert backend.seen_intents[0].reason == "buy_no_same_day_new_high_breakout_entry"
    assert backend.seen_intents[0].size == Decimal("8")
    assert backend.seen_ledger is not None
    converted = backend.seen_ledger.positions["no-token-16"]
    assert converted.ordinary_open_size == Decimal("0")
    assert converted.breakout_open_size == Decimal("15")
    assert converted.exit_required is False


def test_temperature_scheduler_converts_without_extra_order_when_breakout_target_is_already_met() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(
            candidate_decision_reason="official_new_high_invalidated_lower_exact_bucket",
            intent_reason="buy_no_same_day_new_high_breakout_entry",
            intent_size=Decimal("15"),
        ),
        execution_backend=backend,
        maintenance_service=_ExitMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-breakout-convert-no-gap",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-breakout-convert-no-gap",
        event_slug="evt-maintenance-breakout-convert-no-gap",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-16",
                token_id="yes-token-16",
                yes_token_id="yes-token-16",
                no_token_id="no-token-16",
                condition_id="condition-16",
                raw_label="16C",
                bucket_label="16C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("16"),
                upper_bound_c=Decimal("16"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-breakout-convert-no-gap-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )
    ledger = PaperExecutionLedger(
        positions={
            "no-token-16": PositionThesis(
                position_id="pos:no-token-16",
                token_id="no-token-16",
                status=PositionState.OPEN,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.80"),
                current_price=Decimal("0.80"),
                open_size=Decimal("15"),
                ordinary_open_size=Decimal("15"),
                exit_required=True,
                created_at=now,
                updated_at=now,
            )
        }
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-breakout-convert-no-gap", "chicago", 16),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-breakout-convert-no-gap", "chicago", "16"),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15"), breakout_order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=ledger,
    )

    assert batch.outputs[0].maintenance_result.execution_intents == []
    assert batch.outputs[0].execution_result is None
    assert backend.seen_actions == []
    converted = batch.ledger.positions["no-token-16"]
    assert converted.ordinary_open_size == Decimal("0")
    assert converted.breakout_open_size == Decimal("15")
    assert converted.exit_required is False
    assert batch.exposure.breakout_open_position_sizes_by_token["no-token-16"] == Decimal("15")
    assert batch.exposure.ordinary_open_position_sizes_by_token.get("no-token-16", Decimal("0")) == Decimal("0")


def test_temperature_scheduler_cancels_resting_exit_before_breakout_gap_entry_after_conversion() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(
            candidate_decision_reason="official_new_high_invalidated_lower_exact_bucket",
            intent_reason="buy_no_same_day_new_high_breakout_entry",
            intent_size=Decimal("23"),
        ),
        execution_backend=backend,
        maintenance_service=_RestingExitMaintenanceService(order_id="exit-resting-16"),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-breakout-cancel-exit",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-breakout-cancel-exit",
        event_slug="evt-maintenance-breakout-cancel-exit",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-16",
                token_id="yes-token-16",
                yes_token_id="yes-token-16",
                no_token_id="no-token-16",
                condition_id="condition-16",
                raw_label="16C",
                bucket_label="16C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("16"),
                upper_bound_c=Decimal("16"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-breakout-cancel-exit-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "exit-resting-16": TemperatureOrder(
                order_id="exit-resting-16",
                token_id="no-token-16",
                side=Side.SELL,
                status=TemperatureOrderState.RESTING,
                position_id="pos:no-token-16",
                price=Decimal("0.99"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "no-token-16": PositionThesis(
                position_id="pos:no-token-16",
                token_id="no-token-16",
                status=PositionState.REDUCING,
                resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
                entry_fair_value=Decimal("1"),
                latest_fair_value=Decimal("1"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.80"),
                current_price=Decimal("0.80"),
                open_size=Decimal("15"),
                ordinary_open_size=Decimal("15"),
                exit_required=True,
                created_at=now,
                updated_at=now,
            )
        },
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-breakout-cancel-exit", "chicago", 16),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-breakout-cancel-exit", "chicago", "16"),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15"), breakout_order_shares=Decimal("23")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=ledger,
    )

    assert batch.outputs[0].execution_result is not None
    assert backend.seen_actions == ["cancel", "create"]
    assert backend.seen_intents[0].order_id == "exit-resting-16"
    assert backend.seen_intents[0].reason == "ordinary_position_converted_to_breakout"
    assert backend.seen_intents[1].reason == "buy_no_same_day_new_high_breakout_entry"
    assert backend.seen_intents[1].size == Decimal("8")


def test_temperature_scheduler_still_blocks_breakout_buy_no_entries_during_maintenance() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(
            candidate_decision_reason="official_new_high_invalidated_lower_exact_bucket",
            intent_reason="buy_no_same_day_new_high_breakout_entry",
        ),
        execution_backend=backend,
        maintenance_service=TemperatureInventoryMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-maintenance-breakout",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-maintenance-breakout",
        event_slug="evt-maintenance-breakout",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-19",
                token_id="yes-token-19",
                yes_token_id="yes-token-19",
                no_token_id="no-token-19",
                condition_id="condition-19",
                raw_label="19C",
                bucket_label="19C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("19"),
                upper_bound_c=Decimal("19"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-maintenance-breakout-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-maintenance-breakout", "chicago", 19),
                forecast_snapshot=_forecast_snapshot("forecast-maintenance-breakout", "chicago", "19"),
                maintenance_only=True,
                allow_ordinary_buy_no_entry_during_maintenance=True,
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=PaperExecutionLedger(),
    )

    assert batch.outputs[0].cycle_result.execution_intents[0].reason == "buy_no_same_day_new_high_breakout_entry"
    assert batch.outputs[0].execution_result is None
    assert backend.seen_actions == []


def test_temperature_scheduler_executes_breakout_only_entries_without_inventory_maintenance() -> None:
    now = datetime.now(UTC)
    backend = _RecordingExecutionBackend()
    scheduler = TemperaturePaperScheduler(
        runtime=_MaintenanceOnlyRuntime(
            candidate_decision_reason="official_new_high_invalidated_lower_exact_bucket",
            intent_reason="buy_no_same_day_new_high_breakout_entry",
        ),
        execution_backend=backend,
        maintenance_service=_HoldMaintenanceService(),
    )
    event = TemperatureMarketEvent(
        market_event_id="event-breakout-only",
        city_key="chicago",
        display_name="Chicago",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-breakout-only",
        event_slug="evt-breakout-only",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KORD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-19",
                token_id="yes-token-19",
                yes_token_id="yes-token-19",
                no_token_id="no-token-19",
                condition_id="condition-19",
                raw_label="19C",
                bucket_label="19C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("19"),
                upper_bound_c=Decimal("19"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    run = TemperatureRun(
        run_id="scheduler-breakout-only-test",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    batch = scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=event,
                distribution=_distribution("dist-breakout-only", "chicago", 19),
                forecast_snapshot=_forecast_snapshot("forecast-breakout-only", "chicago", "19"),
                breakout_only=True,
                skip_inventory_maintenance=True,
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(order_shares=Decimal("15")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        ledger=PaperExecutionLedger(),
    )

    assert batch.outputs[0].maintenance_result.execution_intents == []
    assert batch.outputs[0].execution_result is not None
    assert backend.seen_actions == ["create"]


def test_temperature_scheduler_passes_fixed_order_shares_to_maintenance() -> None:
    now = datetime.now(UTC)
    maintenance = _CaptureMaintenanceService()
    scheduler = TemperaturePaperScheduler(
        runtime=_FakeRuntime(),
        maintenance_service=maintenance,
    )
    run = TemperatureRun(
        run_id="scheduler-fixed-sized-maintenance",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.READY,
        started_at=now,
        updated_at=now,
    )

    scheduler.run_batch(
        run=run,
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event("event-jakarta", "token-jakarta", "jakarta"),
                distribution=_distribution("dist-jakarta", "jakarta", 21),
                forecast_snapshot=_forecast_snapshot("forecast-jakarta", "jakarta", "21"),
            )
        ],
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert maintenance.seen_configured_order_shares == Decimal("10.000000")
