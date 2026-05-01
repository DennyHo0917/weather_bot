from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from pm_path_arb.temperature.alpha import ScoredTemperatureOpportunity
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.orchestration import TemperaturePaperCycleInput, TemperatureTopKSelectionService
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import TemperatureBucketShape, TemperatureMarketState, TemperatureMetric


class _FakePreviewCycleService:
    def __init__(self, previews_by_event_id: dict[str, object]) -> None:
        self._previews_by_event_id = previews_by_event_id

    def evaluate_event(self, *, event, **kwargs):
        del kwargs
        return self._previews_by_event_id[event.market_event_id]


def _event(event_id: str, city_key: str, token_id: str) -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id=event_id,
        city_key=city_key,
        display_name=city_key.title(),
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id=event_id,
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
                condition_id=f"condition-{token_id}",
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


def _cycle_input(event: TemperatureMarketEvent) -> TemperaturePaperCycleInput:
    return TemperaturePaperCycleInput(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id=f"dist:{event.market_event_id}",
            city_key=event.city_key,
            target_date=event.target_date,
            probabilities_by_temp_c={21: Decimal("1")},
            support_min_c=21,
            support_max_c=21,
            generated_at=datetime.now(UTC),
        ),
        forecast_snapshot=ForecastSnapshot(
            forecast_snapshot_id=f"forecast:{event.market_event_id}",
            city_key=event.city_key,
            target_date=event.target_date,
            built_at=datetime.now(UTC),
            freshness_ok=True,
            provider_disagreement_score=Decimal("1"),
        ),
    )


def _preview(event: TemperatureMarketEvent, *, final_score: str) -> object:
    token_id = event.buckets[0].token_id
    return SimpleNamespace(
        risk_batch=SimpleNamespace(
            approved=[
                SimpleNamespace(
                    envelope=SimpleNamespace(
                        candidate=SimpleNamespace(token_id=token_id)
                    )
                )
            ]
        ),
        scored_opportunities=[
            ScoredTemperatureOpportunity(
                score_id=f"score:{event.market_event_id}:{token_id}",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=token_id,
                estimate_id=f"estimate:{event.market_event_id}",
                pricing_id=f"pricing:{token_id}",
                bucket_probability=Decimal("0.40"),
                entry_ev_net=Decimal("0.08"),
                confidence_score=Decimal("0.70"),
                execution_score=Decimal("0.90"),
                final_score=Decimal(final_score),
                rank_within_event=1,
                created_at=datetime.now(UTC),
            )
        ],
    )


def _preview_with_forced_buy_no(
    event: TemperatureMarketEvent,
    *,
    token_id: str,
    decision_reason: str = "same_day_prediction_outside_range_no",
) -> object:
    return SimpleNamespace(
        risk_batch=SimpleNamespace(
            approved=[
                SimpleNamespace(
                    envelope=SimpleNamespace(
                        candidate=SimpleNamespace(
                            token_id=token_id,
                            side="buy_no",
                            decision_reason=decision_reason,
                        )
                    )
                )
            ]
        ),
        scored_opportunities=[
            ScoredTemperatureOpportunity(
                score_id=f"score:{event.market_event_id}:{token_id}",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=token_id,
                estimate_id=f"estimate:{event.market_event_id}",
                pricing_id=f"pricing:{token_id}",
                bucket_probability=Decimal("1"),
                entry_ev_net=Decimal("0.04"),
                confidence_score=Decimal("1"),
                execution_score=Decimal("1"),
                final_score=Decimal("0.04"),
                rank_within_event=1,
                created_at=datetime.now(UTC),
            )
        ],
    )


def test_top_k_selection_service_keeps_only_top_ranked_buckets() -> None:
    london = _event("event-london", "london", "token-london")
    shanghai = _event("event-shanghai", "shanghai", "token-shanghai")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                shanghai.market_event_id: _preview(shanghai, final_score="0.05"),
            }
        )
    )

    filtered_inputs, selected_scores = service.filter_cycle_inputs(
        cycle_inputs=[_cycle_input(london), _cycle_input(shanghai)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime.now(UTC),
    )

    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == ["event-london"]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert [score.token_id for score in selected_scores] == ["token-london"]
    assert selected_scores[0].global_rank == 1


def test_top_k_selection_service_keeps_existing_inventory_events_for_maintenance() -> None:
    london = _event("event-london", "london", "token-london")
    shanghai = _event("event-shanghai", "shanghai", "token-shanghai")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                shanghai.market_event_id: _preview(shanghai, final_score="0.05"),
            }
        )
    )

    filtered_inputs, _selected_scores = service.filter_cycle_inputs(
        cycle_inputs=[_cycle_input(london), _cycle_input(shanghai)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(open_order_token_ids={"token-shanghai"}),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime.now(UTC),
    )

    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == [
        "event-london",
        "event-shanghai",
    ]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert filtered_inputs[1].allowed_token_ids == ()


def test_top_k_selection_service_reports_ordinary_buy_no_preview_gate_diagnostics() -> None:
    london = _event("event-london", "london", "token-london")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: SimpleNamespace(
                    risk_batch=SimpleNamespace(approved=[]),
                    candidate_envelopes=[],
                    scored_opportunities=[],
                    same_day_no_skip_counts={"forecast_peak_window_closed": 1},
                )
            }
        )
    )

    filtered_inputs, selected_scores, diagnostics = service.filter_cycle_inputs_with_diagnostics(
        cycle_inputs=[_cycle_input(london)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime(2026, 4, 1, 12, tzinfo=UTC),
    )

    assert filtered_inputs == []
    assert selected_scores == []
    assert diagnostics["selection_ordinary_buy_no_input"] == 1
    assert diagnostics["selection_preview_skip_forecast_peak_window_closed"] == 1
    assert diagnostics["selection_top_k_filtered_ordinary_buy_no_input"] == 1


def test_top_k_selection_service_keeps_qualified_yes_band_paper_inputs_without_tokens() -> None:
    london = _event("event-london", "london", "token-london")
    madrid = _event("event-madrid", "madrid", "token-madrid")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                madrid.market_event_id: SimpleNamespace(
                    risk_batch=SimpleNamespace(approved=[]),
                    candidate_envelopes=[],
                    scored_opportunities=[],
                    same_day_no_skip_counts={"protected_band": 3},
                    yes_band_paper_counts={
                        "yes_band_paper_record": 1,
                        "yes_band_paper_qualified": 1,
                    },
                    yes_band_paper_records=[
                        SimpleNamespace(qualified=True, reason="basket_cost_below_max")
                    ],
                ),
            }
        )
    )

    filtered_inputs, selected_scores, diagnostics = service.filter_cycle_inputs_with_diagnostics(
        cycle_inputs=[_cycle_input(london), _cycle_input(madrid)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime(2026, 4, 1, 12, tzinfo=UTC),
    )

    assert [score.token_id for score in selected_scores] == ["token-london"]
    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == [
        "event-london",
        "event-madrid",
    ]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert filtered_inputs[1].allowed_token_ids == ()
    assert diagnostics["selection_preview_yes_band_paper_qualified"] == 1
    assert diagnostics["selection_forced_yes_band_paper_input"] == 1
    assert diagnostics["selection_kept_yes_band_paper_input"] == 1


def test_top_k_selection_service_keeps_qualified_pre_breakout_paper_inputs_without_tokens() -> None:
    london = _event("event-london", "london", "token-london")
    madrid = _event("event-madrid", "madrid", "token-madrid")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                madrid.market_event_id: SimpleNamespace(
                    risk_batch=SimpleNamespace(approved=[]),
                    candidate_envelopes=[],
                    scored_opportunities=[],
                    same_day_no_skip_counts={"forecast_peak_window_closed": 1},
                    pre_breakout_paper_counts={
                        "pre_breakout_paper_record": 1,
                        "pre_breakout_paper_qualified": 1,
                    },
                    pre_breakout_paper_records=[
                        SimpleNamespace(qualified=True, reason="qualified")
                    ],
                ),
            }
        )
    )

    filtered_inputs, selected_scores, diagnostics = service.filter_cycle_inputs_with_diagnostics(
        cycle_inputs=[_cycle_input(london), _cycle_input(madrid)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime(2026, 4, 1, 12, tzinfo=UTC),
    )

    assert [score.token_id for score in selected_scores] == ["token-london"]
    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == [
        "event-london",
        "event-madrid",
    ]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert filtered_inputs[1].allowed_token_ids == ()
    assert diagnostics["selection_preview_skip_forecast_peak_window_closed"] == 1
    assert diagnostics["selection_preview_pre_breakout_paper_qualified"] == 1
    assert diagnostics["selection_forced_pre_breakout_paper_input"] == 1
    assert diagnostics["selection_kept_pre_breakout_paper_input"] == 1


def test_top_k_selection_service_keeps_forced_same_day_buy_no_tokens() -> None:
    london = _event("event-london", "london", "token-london")
    madrid = _event("event-madrid", "madrid", "token-madrid")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                madrid.market_event_id: _preview_with_forced_buy_no(
                    madrid,
                    token_id="no-token-madrid",
                ),
            }
        )
    )

    filtered_inputs, selected_scores = service.filter_cycle_inputs(
        cycle_inputs=[_cycle_input(london), _cycle_input(madrid)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime.now(UTC),
    )

    assert [score.token_id for score in selected_scores] == ["token-london"]
    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == [
        "event-london",
        "event-madrid",
    ]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert filtered_inputs[1].allowed_token_ids == ("no-token-madrid",)


def test_top_k_selection_service_keeps_forced_same_day_breakout_buy_no_tokens() -> None:
    london = _event("event-london", "london", "token-london")
    madrid = _event("event-madrid", "madrid", "token-madrid")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                madrid.market_event_id: _preview_with_forced_buy_no(
                    madrid,
                    token_id="no-token-madrid-16c",
                    decision_reason="official_new_high_invalidated_lower_exact_bucket",
                ),
            }
        )
    )

    filtered_inputs, selected_scores = service.filter_cycle_inputs(
        cycle_inputs=[_cycle_input(london), _cycle_input(madrid)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime.now(UTC),
    )

    assert [score.token_id for score in selected_scores] == ["token-london"]
    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == [
        "event-london",
        "event-madrid",
    ]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert filtered_inputs[1].allowed_token_ids == ("no-token-madrid-16c",)


def test_top_k_selection_service_keeps_forced_same_day_band_buy_no_tokens() -> None:
    london = _event("event-london", "london", "token-london")
    madrid = _event("event-madrid", "madrid", "token-madrid")
    service = TemperatureTopKSelectionService(
        preview_cycle_service=_FakePreviewCycleService(
            {
                london.market_event_id: _preview(london, final_score="0.09"),
                madrid.market_event_id: _preview_with_forced_buy_no(
                    madrid,
                    token_id="no-token-madrid-19c",
                    decision_reason="same_day_prediction_outside_range_no",
                ),
            }
        )
    )

    filtered_inputs, selected_scores = service.filter_cycle_inputs(
        cycle_inputs=[_cycle_input(london), _cycle_input(madrid)],
        top_k=1,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=None,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=datetime.now(UTC),
    )

    assert [score.token_id for score in selected_scores] == ["token-london"]
    assert [cycle_input.event.market_event_id for cycle_input in filtered_inputs] == [
        "event-london",
        "event-madrid",
    ]
    assert filtered_inputs[0].allowed_token_ids == ("token-london",)
    assert filtered_inputs[1].allowed_token_ids == ("no-token-madrid-19c",)
