from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.execution import (
    PaperExecutionLedger,
    PaperFillModel,
    TemperaturePaperExecutionSimulator,
)
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    PositionThesis,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperatureOrder,
)
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.orchestration import (
    TemperatureInventoryMaintenanceService,
    TemperaturePaperCycleInput,
    TemperaturePaperRuntime,
    TemperaturePaperScheduler,
)
from pm_path_arb.temperature.persistence import FileDecisionLogStore, FileExecutionJournalStore
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    PositionState,
    ProviderKind,
    ProviderStatus,
    ResolutionState,
    TemperatureBucketShape,
    TemperatureMetric,
    TemperatureMarketState,
    TemperatureOrderState,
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
    assert len(batch.ledger.positions) == 0
    assert batch.outputs[0].execution_result is None
    assert batch.outputs[0].cycle_result.planned_candidates[0].side == "buy_yes"
    assert batch.exposure.global_notional_usd == Decimal("0")


def test_temperature_inventory_maintenance_cancels_stale_next_day_buy_no_orders_after_anchor_shift() -> None:
    event = TemperatureMarketEvent(
        market_event_id="event-next-day-no-maintenance",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 3),
        event_id="evt-next-day-no-maintenance",
        event_slug="evt-next-day-no-maintenance",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="EGLC",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-14",
                token_id="yes-token-14",
                yes_token_id="yes-token-14",
                no_token_id="no-token-14",
                condition_id="condition-14",
                raw_label="14C",
                bucket_label="14C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("14"),
                upper_bound_c=Decimal("14"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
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
        ],
    )
    now = datetime.now(UTC)
    ledger = PaperExecutionLedger(
        open_orders={
            "order-next-day-no-19": TemperatureOrder(
                order_id="order-next-day-no-19",
                token_id="no-token-19",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-next-day-no-19",
                rationale="buy_no_next_day_band_entry",
                price=Decimal("0.95"),
                original_size=Decimal("5"),
                open_size=Decimal("5"),
                created_at=now,
                updated_at=now,
            )
        }
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-next-day-no-14",
            token_id="no-token-14",
            bucket_probability=Decimal("1"),
            fair_value=Decimal("1"),
            entry_price_target=Decimal("0.95"),
            exit_price_target=Decimal("0.98"),
            ev_net_entry=Decimal("0.04"),
            ev_net_exit=Decimal("1"),
            explanation=PricingExplanation(
                provider_ids=[],
                fee_cost=Decimal("0"),
                fill_penalty=Decimal("0"),
                stale_penalty=Decimal("0"),
                formula_version="buy_no_next_day_band_v1",
                entry_price_assumption=Decimal("0.95"),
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
        cancel_stale_next_day_buy_no_orders=True,
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action.value == "cancel"
    assert result.execution_intents[0].reason == "forecast_anchor_shifted"


def test_temperature_inventory_maintenance_lists_passive_exit_when_position_nears_order_shares() -> None:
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
                open_size=Decimal("14.91"),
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
    assert result.execution_intents[0].size == Decimal("14.91")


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
