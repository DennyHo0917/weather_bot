from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.temperature.execution import PaperFillModel
from pm_path_arb.temperature.execution.simulator import PaperExecutionLedger
from pm_path_arb.temperature.forecast import ForecastProviderRegistry, TemperatureForecastPipelineService
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.common.types import Side
from pm_path_arb.temperature.types import TemperatureOrderState
from pm_path_arb.temperature.orchestration import (
    TemperatureForecastCycleBuilder,
    TemperaturePaperCycleInput,
    TemperaturePaperSessionService,
    TemperaturePaperSessionStep,
    TemperaturePaperTimelinePlanner,
)
from pm_path_arb.temperature.persistence import FileDecisionLogStore, FileExecutionJournalStore
from pm_path_arb.temperature.replay import FileTemperatureReplayDataset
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


class SequencedOpenMeteoProvider:
    provider_id = "open_meteo"
    provider_kind = ProviderKind.PRIMARY

    def __init__(self, highs: list[str]) -> None:
        self._highs = list(highs)
        self.call_count = 0

    def fetch(self, request) -> ProviderForecast:
        now = datetime.now(UTC)
        index = min(self.call_count, len(self._highs) - 1)
        self.call_count += 1
        return ProviderForecast(
            provider_forecast_id=f"open_meteo:{request.city_key}:{request.target_date.isoformat()}:{self.call_count}",
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="Open-Meteo",
            status=ProviderStatus.SUCCESS,
            lifecycle_state=ForecastLifecycleState.NORMALIZED,
            provider_timestamp=now,
            fetched_at=now,
            high_c=Decimal(self._highs[index]),
        )


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"], max_days_ahead=0),
        forecast=TemperatureForecastConfig(
            providers=["open_meteo"],
            min_quorum=1,
            provider_cache_ttl_minutes=0,
        ),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )


def _event(*, best_bid: str = "0.49", best_ask: str = "0.51") -> TemperatureMarketEvent:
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
                best_bid=Decimal(best_bid),
                best_ask=Decimal(best_ask),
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


def _city() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="london",
        requested_name="London",
        display_name="London",
        timezone="Europe/London",
        latitude=51.5072,
        longitude=-0.1276,
        country_code="GB",
        country="United Kingdom",
    )


def test_temperature_paper_session_runs_and_exports_replay_dataset(tmp_path) -> None:
    decision_log_store = FileDecisionLogStore(tmp_path / "decision_log.jsonl")
    execution_journal_store = FileExecutionJournalStore(tmp_path / "journals")
    replay_dataset_store = FileTemperatureReplayDataset(tmp_path / "replay")
    service = TemperaturePaperSessionService(
        decision_log_store=decision_log_store,
        execution_journal_store=execution_journal_store,
        replay_dataset_store=replay_dataset_store,
    )
    now = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)

    result = service.run_session(
        strategy_config=_strategy_config(),
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event(),
                distribution=_distribution(),
                forecast_snapshot=_forecast_snapshot(),
            )
        ],
        now=now,
        run_id="paper-session-1",
        apply_top_k_selection=False,
    )

    assert result.run.status is TemperatureRunState.STOPPED
    assert result.replay_dataset_path is not None
    assert result.replay_dataset_path.exists()
    bundle = replay_dataset_store.load(run_id="paper-session-1")
    assert bundle.config["run_id"] == "paper-session-1"
    assert len(bundle.cycle_summaries) == 1
    assert result.batch_result.ledger.open_orders == {}
    assert len(result.batch_result.outputs) == 1
    assert result.batch_result.outputs[0].cycle_summary.market_event_id == "event-1"


def test_temperature_paper_timeline_planner_builds_t1_steps() -> None:
    planner = TemperaturePaperTimelinePlanner()
    now = datetime.now(UTC)

    steps = planner.build_t1_steps(
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event(best_bid="0.20", best_ask="0.24"),
                distribution=_distribution(),
                forecast_snapshot=_forecast_snapshot(),
                remaining_t1_cycles=3,
            )
        ],
        started_at=now,
        t1_seconds=180,
        step_count=3,
    )

    assert len(steps) == 3
    assert steps[0].at == now
    assert steps[1].at == now + timedelta(seconds=180)
    assert steps[2].cycle_inputs[0].remaining_t1_cycles == 1


def test_temperature_paper_session_timeline_reprices_resting_entry(tmp_path) -> None:
    service = TemperaturePaperSessionService(fill_model=PaperFillModel.NO_FILL)
    now = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)
    initial_ledger = PaperExecutionLedger(
        open_orders={
            "event-1:token-1:create": TemperatureOrder(
                order_id="event-1:token-1:create",
                token_id="token-1",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-1",
                price=Decimal("0.20"),
                original_size=Decimal("50"),
                open_size=Decimal("50"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.run_timeline(
        strategy_config=_strategy_config(),
        steps=[
            TemperaturePaperSessionStep(
                at=now,
                cycle_inputs=[
                    TemperaturePaperCycleInput(
                        event=_event(best_bid="0.20", best_ask="0.24"),
                        distribution=_distribution(),
                        forecast_snapshot=_forecast_snapshot(),
                    )
                ],
            ),
            TemperaturePaperSessionStep(
                at=now + timedelta(seconds=181),
                cycle_inputs=[
                    TemperaturePaperCycleInput(
                        event=_event(best_bid="0.20", best_ask="0.24"),
                        distribution=_distribution(),
                        forecast_snapshot=_forecast_snapshot(),
                    )
                ],
            ),
        ],
        run_id="paper-session-timeline-1",
        export_replay_dataset=False,
        initial_ledger=initial_ledger,
        apply_top_k_selection=False,
    )

    assert len(result.step_results) == 2
    assert result.step_results[1].outputs[0].maintenance_result.execution_intents[0].action.value == "replace"
    repriced_order = result.batch_result.ledger.open_orders["event-1:token-1:create"]
    assert repriced_order.price == Decimal("0.21")
    assert repriced_order.repricing_count == 1


def test_temperature_paper_session_run_t1_session_reprices_resting_entry() -> None:
    service = TemperaturePaperSessionService(fill_model=PaperFillModel.NO_FILL)
    now = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)
    initial_ledger = PaperExecutionLedger(
        open_orders={
            "event-1:token-1:create": TemperatureOrder(
                order_id="event-1:token-1:create",
                token_id="token-1",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-1",
                price=Decimal("0.20"),
                original_size=Decimal("50"),
                open_size=Decimal("50"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.run_t1_session(
        strategy_config=_strategy_config(),
        cycle_inputs=[
            TemperaturePaperCycleInput(
                event=_event(best_bid="0.20", best_ask="0.24"),
                distribution=_distribution(),
                forecast_snapshot=_forecast_snapshot(),
            )
        ],
        now=now,
        step_count=2,
        run_id="paper-session-auto-t1-1",
        export_replay_dataset=False,
        initial_ledger=initial_ledger,
        apply_top_k_selection=False,
    )

    assert len(result.step_results) == 2
    assert result.step_results[1].outputs[0].maintenance_result.execution_intents[0].action.value == "replace"


def test_temperature_paper_session_strategy_gating_uses_event_local_date() -> None:
    service = TemperaturePaperSessionService()
    same_local_day_input = TemperaturePaperCycleInput(
        event=_event().model_copy(update={"timezone": "Asia/Shanghai", "target_date": date(2026, 4, 2)}),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["shanghai"], max_days_ahead=0),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )

    annotated = service._annotate_cycle_input_strategy(
        cycle_input=same_local_day_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 17, 0, tzinfo=UTC),
    )

    assert annotated.allow_buy_yes is True
    assert annotated.allow_buy_no is True


def test_temperature_paper_session_strategy_gating_switches_at_event_local_midnight() -> None:
    service = TemperaturePaperSessionService()
    cycle_input = TemperaturePaperCycleInput(
        event=_event().model_copy(update={"timezone": "Asia/Shanghai", "target_date": date(2026, 4, 2)}),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["shanghai"], max_days_ahead=0),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )

    before_midnight = service._annotate_cycle_input_strategy(
        cycle_input=cycle_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 15, 59, 59, tzinfo=UTC),
    )
    at_midnight = service._annotate_cycle_input_strategy(
        cycle_input=cycle_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 16, 0, 0, tzinfo=UTC),
    )

    assert before_midnight.allow_buy_no is False
    assert at_midnight.allow_buy_no is True


def test_temperature_paper_session_run_forecast_t1_session_refreshes_forecast_each_step() -> None:
    provider = SequencedOpenMeteoProvider(["21.0", "22.0"])
    event = _event(best_bid="0.20", best_ask="0.24").model_copy(
        update={
            "buckets": [
                TemperatureBucketMarket(
                    bucket_market_id="bucket-21",
                    token_id="token-21",
                    condition_id="condition-21",
                    raw_label="21C",
                    bucket_label="21C",
                    bucket_shape=TemperatureBucketShape.EXACT,
                    lower_bound_c=Decimal("21"),
                    upper_bound_c=Decimal("21"),
                    best_bid=Decimal("0.20"),
                    best_ask=Decimal("0.24"),
                    tick_size=Decimal("0.01"),
                    min_order_size=Decimal("1"),
                ),
                TemperatureBucketMarket(
                    bucket_market_id="bucket-22",
                    token_id="token-22",
                    condition_id="condition-22",
                    raw_label="22C",
                    bucket_label="22C",
                    bucket_shape=TemperatureBucketShape.EXACT,
                    lower_bound_c=Decimal("22"),
                    upper_bound_c=Decimal("22"),
                    best_bid=Decimal("0.20"),
                    best_ask=Decimal("0.24"),
                    tick_size=Decimal("0.01"),
                    min_order_size=Decimal("1"),
                ),
            ]
        }
    )
    session = TemperaturePaperSessionService(
        fill_model=PaperFillModel.NO_FILL,
        forecast_cycle_builder=TemperatureForecastCycleBuilder(
            forecast_service=TemperatureForecastPipelineService(
                registry=ForecastProviderRegistry([provider])
            )
        ),
    )
    now = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)

    result = session.run_forecast_t1_session(
        strategy_config=_strategy_config(),
        events=[event],
        cities_by_key={"london": _city()},
        now=now,
        step_count=2,
        run_id="paper-forecast-auto-1",
        export_replay_dataset=False,
        apply_top_k_selection=False,
    )

    assert provider.call_count == 2
    assert len(result.step_results) == 2
    assert result.step_results[0].outputs[0].cycle_input.forecast_snapshot.providers[0].high_c == Decimal("21.0")
    assert result.step_results[1].outputs[0].cycle_input.forecast_snapshot.providers[0].high_c == Decimal("22.0")


def test_temperature_paper_session_strategy_gating_blocks_future_day_events_even_when_max_days_ahead_is_enabled() -> None:
    service = TemperaturePaperSessionService()
    future_day_input = TemperaturePaperCycleInput(
        event=_event().model_copy(update={"target_date": date(2026, 4, 2)}),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"], max_days_ahead=1),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )

    annotated = service._annotate_cycle_input_strategy(
        cycle_input=future_day_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    assert annotated.allow_buy_yes is False
    assert annotated.allow_buy_no is False


def test_temperature_paper_session_strategy_gating_can_disable_yes_chain_entirely() -> None:
    service = TemperaturePaperSessionService()
    same_day_input = TemperaturePaperCycleInput(
        event=_event().model_copy(update={"target_date": date(2026, 4, 1)}),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"], max_days_ahead=1),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_yes=False, buy_no=True),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )

    annotated = service._annotate_cycle_input_strategy(
        cycle_input=same_day_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    assert annotated.allow_buy_yes is False
    assert annotated.allow_buy_no is True


def test_temperature_paper_session_strategy_gating_blocks_blacklisted_city_entries() -> None:
    service = TemperaturePaperSessionService()
    cycle_input = TemperaturePaperCycleInput(
        event=_event().model_copy(update={"city_key": "shenzhen", "display_name": "Shenzhen"}),
        distribution=_distribution().model_copy(update={"city_key": "shenzhen"}),
        forecast_snapshot=_forecast_snapshot().model_copy(update={"city_key": "shenzhen"}),
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(
            target_cities=["shenzhen"],
            blacklist_cities=["Shenzhen"],
            max_days_ahead=0,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_yes=True, buy_no=True),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )

    annotated = service._annotate_cycle_input_strategy(
        cycle_input=cycle_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    assert annotated.allow_buy_yes is False
    assert annotated.allow_buy_no is False


def test_temperature_paper_session_strategy_gating_blocks_blacklisted_city_breakout_entries() -> None:
    service = TemperaturePaperSessionService()
    cycle_input = TemperaturePaperCycleInput(
        event=_event().model_copy(update={"city_key": "shenzhen", "display_name": "Shenzhen"}),
        distribution=_distribution().model_copy(update={"city_key": "shenzhen"}),
        forecast_snapshot=_forecast_snapshot().model_copy(update={"city_key": "shenzhen"}),
        breakout_only=True,
    )
    strategy_config = TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(
            target_cities=[],
            blacklist_cities=["shenzhen"],
            max_days_ahead=0,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_yes=False, buy_no=True),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )

    annotated = service._annotate_cycle_input_strategy(
        cycle_input=cycle_input,
        strategy_config=strategy_config,
        now=datetime(2026, 4, 1, 10, 0, tzinfo=UTC),
    )

    assert annotated.allow_buy_yes is False
    assert annotated.allow_buy_no is False
