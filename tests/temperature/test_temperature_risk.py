from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.models.audit import ObservedOpenOrder, ObservedPortfolioState
from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint
from pm_path_arb.temperature.models.decisions import TradeCandidate
from pm_path_arb.temperature.models.forecasts import (
    ForecastSnapshot,
    OfficialForecastSnapshot,
    OfficialObservationSnapshot,
    ProviderForecast,
)
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.risk import (
    TemperatureCandidateSelector,
    TemperatureExposureBuilder,
    TemperatureExposureSnapshot,
    TemperatureKillSwitchState,
    TemperatureRiskPolicyService,
)
from pm_path_arb.temperature.risk.limits import CandidateEnvelope
from pm_path_arb.temperature.types import (
    CandidateRiskStatus,
    CandidateState,
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureBucketShape,
    TemperatureMarketState,
    TemperatureMetric,
    TemperatureOrderState,
)


def _bucket(token_id: str, label: str, lower: str | None, upper: str | None, shape: TemperatureBucketShape):
    return TemperatureBucketMarket(
        bucket_market_id=f"bucket-{token_id}",
        token_id=token_id,
        condition_id=f"condition-{token_id}",
        raw_label=label,
        bucket_label=label,
        bucket_shape=shape,
        lower_bound_c=Decimal(lower) if lower is not None else None,
        upper_bound_c=Decimal(upper) if upper is not None else None,
        best_bid=Decimal("0.20"),
        best_ask=Decimal("0.22"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )


def _fair_value(token_id: str, probability: str, ev_net: str, entry_price: str) -> BucketFairValue:
    return BucketFairValue(
        pricing_id=f"pricing-{token_id}",
        token_id=token_id,
        bucket_probability=Decimal(probability),
        fair_value=Decimal(probability),
        entry_price_target=Decimal(entry_price),
        exit_price_target=Decimal("0.40"),
        ev_net_entry=Decimal(ev_net),
        ev_net_exit=Decimal("-0.01"),
        explanation=PricingExplanation(
            provider_ids=["open_meteo", "noaa_gfs", "icon"],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0.01"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal(entry_price),
            exit_price_assumption=Decimal("0.25"),
        ),
    )


def _event(
    state: TemperatureMarketState = TemperatureMarketState.ELIGIBLE,
    *,
    city_key: str = "london",
    display_name: str = "London",
    station_id: str | None = None,
    station_name: str | None = None,
) -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-1",
        city_key=city_key,
        display_name=display_name,
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="evt-1",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id=station_id,
            station_name=station_name,
        ),
        state=state,
        buckets=[
            _bucket("token-1", "20C", "20", "20", TemperatureBucketShape.EXACT),
            _bucket("token-2", "21C", "21", "21", TemperatureBucketShape.EXACT),
            _bucket("token-3", "22C or higher", "22", None, TemperatureBucketShape.OPEN_HIGH),
        ],
    )


def _snapshot(disagreement: str = "1.0", freshness_ok: bool = True) -> ForecastSnapshot:
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        built_at=datetime.now(UTC),
        freshness_ok=freshness_ok,
        provider_disagreement_score=Decimal(disagreement),
    )


def _snapshot_with_provider_alignment(alignment_mode: str) -> ForecastSnapshot:
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        built_at=datetime.now(UTC),
        freshness_ok=True,
        provider_disagreement_score=Decimal("1.0"),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-1",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                fetched_at=datetime.now(UTC),
                metadata={"contract_alignment_mode": alignment_mode},
            )
        ],
    )


def _snapshot_with_same_day_observation_and_forecast(
    *,
    observed_temp_c: str,
    predicted_high_c: str,
    hourly_forecast_temp_c: str | None = None,
    observed_at: datetime | None = None,
) -> ForecastSnapshot:
    effective_observed_at = observed_at or datetime(2026, 4, 1, 4, 0, tzinfo=UTC)
    providers: list[ProviderForecast] = [
        ProviderForecast(
            provider_forecast_id="pf-1",
            provider_id="open_meteo",
            provider_kind=ProviderKind.PRIMARY,
            provider_name="Open-Meteo",
            status=ProviderStatus.SUCCESS,
            lifecycle_state=ForecastLifecycleState.NORMALIZED,
            fetched_at=effective_observed_at,
            hourly_points=(
                []
                if hourly_forecast_temp_c is None
                else [
                    HourlyTemperaturePoint(
                        ts_utc=effective_observed_at,
                        temp_c=Decimal(hourly_forecast_temp_c),
                        temp_ref=Decimal(hourly_forecast_temp_c),
                    )
                ]
            ),
            metadata={"contract_alignment_mode": "station_name_aligned"},
        )
    ]
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        built_at=effective_observed_at,
        freshness_ok=True,
        provider_disagreement_score=Decimal("1.0"),
        providers=providers,
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-1",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 1),
            fetched_at=effective_observed_at,
            latest_observed_temp_c=Decimal(observed_temp_c),
            latest_observed_bucket_c=int(Decimal(observed_temp_c)),
            latest_observed_at=effective_observed_at,
            observed_high_c=Decimal(observed_temp_c),
            observed_high_bucket_c=int(Decimal(observed_temp_c)),
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-1",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 1),
            fetched_at=effective_observed_at,
            predicted_high_c=Decimal(predicted_high_c),
            predicted_high_ref=Decimal(predicted_high_c),
        ),
    )


def test_temperature_candidate_selector_prefers_highest_ev_and_adjacent_neighbor() -> None:
    event = _event()
    selector = TemperatureCandidateSelector()

    candidates = selector.build_candidates(
        event=event,
        fair_values=[
            _fair_value("token-1", "0.35", "0.06", "0.25"),
            _fair_value("token-2", "0.40", "0.08", "0.27"),
            _fair_value("token-3", "0.38", "0.07", "0.26"),
        ],
        forecast_snapshot=_snapshot(),
    )

    assert [candidate.candidate.token_id for candidate in candidates] == ["token-2", "token-3"]


def test_temperature_risk_policy_uses_venue_minimum_when_order_shares_are_unset() -> None:
    event = _event()
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.40", "0.08", "0.27")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-1",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.27"),
            edge=Decimal("0.13"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.27"),
    )
    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("1.000000")


def test_temperature_risk_policy_applies_high_accuracy_city_multiplier() -> None:
    event = _event(city_key="nyc", display_name="New York, New York, United States")
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.98", "0.08", "0.92")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-high-accuracy",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.92"),
            edge=Decimal("0.06"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            city_high_accuracy_multiplier=Decimal("1.10"),
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("11.000000")


def test_temperature_risk_policy_applies_env_configured_high_accuracy_city_multiplier() -> None:
    event = _event(city_key="seattle", display_name="Seattle, Washington, United States")
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.98", "0.08", "0.92")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-high-accuracy-configured",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.92"),
            edge=Decimal("0.06"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            city_high_accuracy_cities=["seattle"],
            city_high_accuracy_multiplier=Decimal("1.10"),
            city_conservative_cities=[],
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("11.000000")


def test_temperature_risk_policy_allows_ordinary_buy_no_when_observed_at_or_above_forecast_high() -> None:
    event = _event()
    bucket = event.buckets[1]
    fair_value = _fair_value(bucket.token_id, "1", "0.06", "0.92")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-observed-at-forecast-high",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.92"),
            edge=Decimal("0.08"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_same_day_observation_and_forecast(
            observed_temp_c="21",
            predicted_high_c="21",
            hourly_forecast_temp_c="19",
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 1, 4, 10, tzinfo=UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.reason == "risk_approved"
    assert result.rejected == []


def test_temperature_risk_policy_ignores_provider_hourly_running_hot_for_ordinary_buy_no() -> None:
    event = _event()
    bucket = event.buckets[1]
    fair_value = _fair_value(bucket.token_id, "1", "0.06", "0.92")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-provider-hourly-ignored",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.92"),
            edge=Decimal("0.08"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_same_day_observation_and_forecast(
            observed_temp_c="18",
            predicted_high_c="21",
            hourly_forecast_temp_c="15.5",
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 1, 4, 10, tzinfo=UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.reason == "risk_approved"
    assert result.rejected == []


def test_temperature_risk_policy_approves_breakout_buy_no_when_observed_at_forecast_high() -> None:
    event = _event()
    bucket = event.buckets[0]
    fair_value = _fair_value(bucket.token_id, "1", "0.09", "0.90")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-breakout-observed-at-forecast-high",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.90"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.09"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="official_new_high_invalidated_lower_exact_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.90"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("15"),
        ),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_same_day_observation_and_forecast(
            observed_temp_c="21",
            predicted_high_c="21",
            hourly_forecast_temp_c="18",
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 1, 4, 10, tzinfo=UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.reason == "risk_approved"
    assert result.rejected == []


def test_temperature_risk_policy_applies_conservative_city_multiplier() -> None:
    event = _event(city_key="jakarta", display_name="Jakarta Pusat, Jakarta, Indonesia")
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.98", "0.08", "0.92")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-conservative",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.92"),
            edge=Decimal("0.06"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            city_conservative_multiplier=Decimal("0.90"),
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("9.000000")


@pytest.mark.parametrize(
    ("market_price", "expected_size"),
    [
        (Decimal("0.88"), Decimal("12.500000")),
        (Decimal("0.92"), Decimal("10.000000")),
        (Decimal("0.95"), Decimal("7.500000")),
        (Decimal("0.96"), Decimal("5.000000")),
    ],
)
def test_temperature_risk_policy_applies_ordinary_price_band_multiplier(
    market_price: Decimal,
    expected_size: Decimal,
) -> None:
    event = _event(city_key="berlin", display_name="Berlin, Germany")
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.99", "0.08", str(market_price))
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id=f"cand-price-band-{market_price}",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=market_price,
            edge=Decimal("0.04"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=market_price,
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == expected_size


def test_temperature_risk_policy_rejects_ordinary_price_above_096_band() -> None:
    event = _event(city_key="berlin", display_name="Berlin, Germany")
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.99", "0.08", "0.97")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-price-band-097",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.97"),
            edge=Decimal("0.02"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.97"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "below_min_order_size"


def test_temperature_risk_policy_does_not_apply_city_multiplier_to_breakout_buy_no() -> None:
    event = _event(
        city_key="nyc",
        display_name="New York, New York, United States",
    ).model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-breakout-city-multiplier"})
    fair_value = _fair_value(bucket.token_id, "1", "0.06", "0.22")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-breakout-city-multiplier",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.22"),
            edge=Decimal("0.78"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="official_new_high_invalidated_lower_exact_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.22"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("15"),
            city_high_accuracy_multiplier=Decimal("1.10"),
        ),
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.60")),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned").model_copy(
            update={
                "official_observation": OfficialObservationSnapshot(
                    observation_id="obs-breakout-city-multiplier",
                    source_name="wunderground.com",
                    status="success",
                    target_date=event.target_date,
                    fetched_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                    observed_high_c=Decimal("21"),
                    observed_high_bucket_c=21,
                    latest_observed_temp_c=Decimal("21"),
                    latest_observed_bucket_c=21,
                    new_high_detected=True,
                    new_high_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                )
            }
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 13, tzinfo=UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("15.000000")


def test_temperature_exposure_builder_does_not_double_count_sell_exit_orders() -> None:
    now = datetime.now(UTC)
    exposure = TemperatureExposureBuilder().from_ledger(
        ledger=PaperExecutionLedger(
            open_orders={
                "exit-1": TemperatureOrder(
                    order_id="exit-1",
                    token_id="token-2",
                    side=Side.SELL,
                    status=TemperatureOrderState.RESTING,
                    position_id="pos-1",
                    price=Decimal("0.99"),
                    original_size=Decimal("15"),
                    open_size=Decimal("15"),
                    created_at=now,
                    updated_at=now,
                )
            },
            positions={
                "token-2": PositionThesis(
                    position_id="pos-1",
                    token_id="token-2",
                    entry_fair_value=Decimal("0.62"),
                    latest_fair_value=Decimal("0.62"),
                    entry_distribution_id="dist-1",
                    latest_distribution_id="dist-1",
                    entry_price=Decimal("0.62"),
                    current_price=Decimal("0.62"),
                    open_size=Decimal("15"),
                    created_at=now,
                    updated_at=now,
                )
            },
        ),
        events=[_event()],
    )

    assert exposure.global_notional_usd == Decimal("9.30")
    assert exposure.open_order_reserved_collateral_usd == Decimal("0")
    assert exposure.open_order_size("token-2") == Decimal("15")
    assert exposure.has_pending_exit_order("token-2") is True
    assert exposure.ordinary_open_position_size("token-2") == Decimal("15")


def test_temperature_exposure_builder_from_ledger_keeps_unmapped_observed_inventory() -> None:
    now = datetime.now(UTC)
    builder = TemperatureExposureBuilder()
    observed_exposure = builder.from_observed_portfolio(
        observed=ObservedPortfolioState(
            open_orders=[
                ObservedOpenOrder(
                    order_id="observed-entry-1",
                    token_id="token-unmapped",
                    side=Side.BUY,
                    open_size=Decimal("4"),
                )
            ],
            position_sizes_by_token={"token-unmapped": Decimal("10")},
            generated_at=now,
        ),
    )

    exposure = builder.from_ledger(
        ledger=PaperExecutionLedger(),
        events=[_event()],
        previous=observed_exposure,
    )

    assert exposure.open_order_size("token-unmapped") == Decimal("4")
    assert exposure.open_position_size("token-unmapped") == Decimal("10")
    assert exposure.ordinary_open_entry_order_size("token-unmapped") == Decimal("4")
    assert exposure.ordinary_open_position_size("token-unmapped") == Decimal("10")
    assert exposure.active_size("token-unmapped") == Decimal("14")


def test_temperature_exposure_builder_from_records_keeps_unmapped_observed_inventory() -> None:
    now = datetime.now(UTC)
    builder = TemperatureExposureBuilder()
    observed_exposure = builder.from_observed_portfolio(
        observed=ObservedPortfolioState(
            open_orders=[
                ObservedOpenOrder(
                    order_id="observed-entry-1",
                    token_id="token-unmapped",
                    side=Side.BUY,
                    open_size=Decimal("4"),
                )
            ],
            position_sizes_by_token={"token-unmapped": Decimal("10")},
            generated_at=now,
        ),
    )

    exposure = builder.from_records(
        order_records=[],
        position_records=[],
        events=[_event()],
        as_of=now,
        previous=observed_exposure,
    )

    assert exposure.open_order_size("token-unmapped") == Decimal("4")
    assert exposure.open_position_size("token-unmapped") == Decimal("10")
    assert exposure.ordinary_open_entry_order_size("token-unmapped") == Decimal("4")
    assert exposure.ordinary_open_position_size("token-unmapped") == Decimal("10")
    assert exposure.active_size("token-unmapped") == Decimal("14")


def test_temperature_risk_policy_uses_configured_order_shares() -> None:
    event = _event()
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.40", "0.08", "0.27")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-fixed-size",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.27"),
            edge=Decimal("0.13"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.27"),
    )
    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("25")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("25.000000")
    assert result.approved[0].decision.reserved_notional_usd == Decimal("6.750000")


def test_temperature_risk_policy_approves_configured_order_shares_without_notional_caps() -> None:
    event = _event()
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.40", "0.08", "0.27")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-too-large",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.27"),
            edge=Decimal("0.13"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.27"),
    )
    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("100")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("100.000000")
    assert result.approved[0].decision.reserved_notional_usd == Decimal("27.000000")


def test_temperature_risk_policy_rejects_on_disagreement_and_kill_switch() -> None:
    event = _event()
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-1",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )
    disagreement_reject = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(
            providers=["open_meteo", "noaa_gfs", "icon"],
            max_disagreement_c=Decimal("2.5"),
        ),
        forecast_snapshot=_snapshot(disagreement="3.1"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )
    buy_no_envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-buy-no-disagreement-exempt",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.22"),
            edge=Decimal("0.78"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "1", "0.08", "0.22"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.22"),
    )
    buy_no_disagreement_approved = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[buy_no_envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(
            providers=["open_meteo", "noaa_gfs", "icon"],
            max_disagreement_c=Decimal("2.5"),
        ),
        forecast_snapshot=_snapshot(disagreement="3.1"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 1, 12, 0, tzinfo=UTC),
    )
    kill_switch_reject = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(manual_stop=True),
        now=datetime.now(UTC),
    )

    assert disagreement_reject.approved == []
    assert disagreement_reject.rejected[0].reason == "forecast_disagreement"
    assert len(buy_no_disagreement_approved.approved) == 1
    assert buy_no_disagreement_approved.rejected == []
    assert kill_switch_reject.rejected[0].reason == "kill_switch_active"


def test_temperature_risk_policy_rejects_when_official_observation_guard_pauses_market() -> None:
    event = _event()
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-observation-guard",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot().model_copy(
            update={
                "official_observation_trading_ok": False,
                "official_observation_trading_reason": "official_observation_stale_after_first_point",
                "official_observation_trading_details": "latest point is too old",
            }
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "official_observation_stale_after_first_point"
    assert result.rejected[0].details == "latest point is too old"


def test_temperature_risk_policy_rejects_station_contract_without_station_aligned_provider() -> None:
    event = _event(station_name="Heathrow")
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-unaligned",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("city_coordinates_fallback"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "resolution_contract_unaligned"


def test_temperature_risk_policy_approves_station_contract_when_provider_is_station_aligned() -> None:
    event = _event(station_name="Heathrow")
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.40", "0.08", "0.27")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-aligned",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.27"),
            edge=Decimal("0.13"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.27"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.rejected == []


def test_temperature_risk_policy_only_rejects_locked_events_after_retiring_entry_caps() -> None:
    event = _event(state=TemperatureMarketState.LOCKED)
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-dup",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    locked_result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(open_position_token_ids={"token-1"}),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )
    cap_result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[
            envelope.model_copy(
                update={
                    "event": _event(),
                    "candidate": envelope.candidate.model_copy(update={"candidate_id": "cand-cap"}),
                }
            )
        ],
        exposure=TemperatureExposureSnapshot(global_notional_usd=Decimal("120")),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert locked_result.rejected[0].reason == "event_locked"
    assert len(cap_result.approved) == 1


def test_temperature_risk_policy_rejects_same_day_without_official_observation() -> None:
    event = _event()
    event = event.model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-same-day",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 12, tzinfo=UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "official_observation_unavailable"


def test_temperature_risk_policy_accepts_same_day_with_official_observation() -> None:
    event = _event()
    event = event.model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[1]
    fair_value = _fair_value("token-2", "0.40", "0.08", "0.27")
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-same-day-ok",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=fair_value.fair_value,
            market_price=Decimal("0.27"),
            edge=Decimal("0.13"),
            ev_net=Decimal("0.08"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=1,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.27"),
    )
    snapshot = _snapshot_with_provider_alignment("station_name_aligned").model_copy(
        update={
            "official_observation": OfficialObservationSnapshot(
                observation_id="obs-1",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=datetime(2026, 4, 2, 11, tzinfo=UTC),
                observed_high_c=Decimal("20"),
                observed_high_bucket_c=20,
            )
        }
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=snapshot,
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 12, tzinfo=UTC),
    )

    assert len(result.approved) == 1


def test_temperature_risk_policy_accepts_same_day_ordinary_buy_no_without_official_observation() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-same-day-buy-no",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.22"),
            edge=Decimal("0.78"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "1", "0.06", "0.22"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.22"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.20")),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 12, tzinfo=UTC),
    )

    assert len(result.approved) == 1
    assert result.rejected == []


def test_temperature_risk_policy_rejects_buy_no_below_configured_floor() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-same-day-buy-no-floor",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.22"),
            edge=Decimal("0.78"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "1", "0.06", "0.22"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.22"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.60")),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 12, tzinfo=UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "buy_no_entry_price_below_floor"


def test_temperature_risk_policy_allows_breakout_buy_no_below_ordinary_floor() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-breakout-below-floor"})
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-breakout-buy-no-floor-exempt",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.22"),
            edge=Decimal("0.78"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="official_new_high_invalidated_lower_exact_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value(bucket.token_id, "1", "0.06", "0.22"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.22"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("15"),
        ),
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.60")),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned").model_copy(
            update={
                "official_observation": OfficialObservationSnapshot(
                    observation_id="obs-breakout-floor-exempt",
                    source_name="wunderground.com",
                    status="success",
                    target_date=event.target_date,
                    fetched_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                    observed_high_c=Decimal("21"),
                    observed_high_bucket_c=21,
                    latest_observed_temp_c=Decimal("21"),
                    latest_observed_bucket_c=21,
                    new_high_detected=True,
                    new_high_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                )
            }
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 13, tzinfo=UTC),
    )

    assert len(result.approved) == 1
    assert result.rejected == []


def test_temperature_risk_policy_rejects_same_day_breakout_buy_no_without_official_observation() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-same-day-breakout-no-obs",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.90"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.09"),
            forecast_snapshot_id="forecast-1",
            risk_status=CandidateRiskStatus.PENDING,
            state=CandidateState.PRICED,
            decision_reason="official_new_high_invalidated_lower_exact_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "1", "0.09", "0.90"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.90"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("15"),
        ),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned"),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 12, tzinfo=UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "official_observation_unavailable"


def test_temperature_risk_policy_ignores_event_churn_limit() -> None:
    event = _event()
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-churn",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(unfilled_churn_by_event={event.market_event_id: 8}),
        risk=TemperatureRiskConfig(),
        execution=TemperatureExecutionConfig(max_unfilled_churn_per_event=8),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1


def test_temperature_risk_policy_ignores_bucket_count_cap_for_entries() -> None:
    event = _event()
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-bucket-cap",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(active_bucket_count_by_event={event.market_event_id: 8}),
        risk=TemperatureRiskConfig(max_buckets_per_event=1, order_shares=Decimal("4")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1


def test_temperature_risk_policy_ignores_duplicate_inventory_for_entries() -> None:
    event = _event()
    bucket = event.buckets[0]
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-duplicate-ok",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=bucket.token_id,
            fair_value=Decimal("0.35"),
            market_price=Decimal("0.25"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.06"),
            forecast_snapshot_id="forecast-1",
            decision_reason="positive_ev",
        ),
        event=event,
        bucket=bucket,
        fair_value=_fair_value("token-1", "0.35", "0.06", "0.25"),
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.25"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(
            open_position_token_ids={bucket.token_id},
            open_position_sizes_by_token={bucket.token_id: Decimal("2")},
        ),
        risk=TemperatureRiskConfig(order_shares=Decimal("5")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1


def test_temperature_risk_policy_allows_ordinary_buy_no_beyond_bucket_count_cap() -> None:
    event = _event()
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-1"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-1",
        token_id="no-token-1",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.95"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.04"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.95"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-band-no",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-1",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.95"),
            edge=Decimal("0.05"),
            ev_net=Decimal("0.04"),
            forecast_snapshot_id="forecast-1",
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.95"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(active_bucket_count_by_event={event.market_event_id: 2}),
        risk=TemperatureRiskConfig(max_buckets_per_event=2),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1


def test_temperature_risk_policy_rejects_ordinary_buy_no_when_ordinary_slot_is_already_occupied() -> None:
    event = _event()
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-ordinary"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-ordinary",
        token_id="no-token-ordinary",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.80"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.19"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.80"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-size-cap",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-ordinary",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.80"),
            edge=Decimal("0.20"),
            ev_net=Decimal("0.19"),
            forecast_snapshot_id="forecast-1",
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.80"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(
            open_position_token_ids={"no-token-ordinary"},
            open_position_sizes_by_token={"no-token-ordinary": Decimal("10")},
            ordinary_open_position_sizes_by_token={"no-token-ordinary": Decimal("10")},
        ),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "buy_no_size_limit_reached"


def test_temperature_risk_policy_allows_dual_source_entries_but_only_one_per_source_for_same_token() -> None:
    event = _event()
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-shared"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-shared",
        token_id="no-token-shared",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.92"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.19"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.92"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    ordinary_1 = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-1",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-shared",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.92"),
            edge=Decimal("0.08"),
            ev_net=Decimal("0.19"),
            forecast_snapshot_id="forecast-1",
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )
    ordinary_2 = ordinary_1.model_copy(
        update={
            "candidate": ordinary_1.candidate.model_copy(update={"candidate_id": "cand-ordinary-2"}),
        }
    )
    breakout = ordinary_1.model_copy(
        update={
            "candidate": ordinary_1.candidate.model_copy(
                update={
                    "candidate_id": "cand-breakout-1",
                    "decision_reason": "official_new_high_invalidated_lower_exact_bucket",
                }
            )
        }
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[ordinary_1, ordinary_2, breakout],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10"), breakout_order_shares=Decimal("23")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 3, 13, tzinfo=UTC),
    )

    assert [approved.envelope.candidate.candidate_id for approved in result.approved] == [
        "cand-ordinary-1",
        "cand-breakout-1",
    ]
    assert [approved.decision.proposed_size for approved in result.approved] == [
        Decimal("10.000000"),
        Decimal("23.000000"),
    ]
    assert len(result.rejected) == 1
    assert result.rejected[0].candidate_id == "cand-ordinary-2"
    assert result.rejected[0].reason == "buy_no_size_limit_reached"


def test_temperature_risk_policy_keeps_ordinary_buy_no_size_unchanged_by_breakout_inventory() -> None:
    event = _event()
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-ordinary"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-ordinary",
        token_id="no-token-ordinary",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.92"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.19"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.92"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-top-up",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-ordinary",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.92"),
            edge=Decimal("0.08"),
            ev_net=Decimal("0.19"),
            forecast_snapshot_id="forecast-1",
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.92"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(
            open_position_token_ids={"no-token-ordinary"},
            open_position_sizes_by_token={"no-token-ordinary": Decimal("60")},
            breakout_open_position_sizes_by_token={"no-token-ordinary": Decimal("60")},
        ),
        risk=TemperatureRiskConfig(order_shares=Decimal("50")),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert len(result.approved) == 1
    assert result.approved[0].decision.proposed_size == Decimal("50.000000")


def test_temperature_risk_policy_blocks_ordinary_buy_no_while_exit_is_pending() -> None:
    event = _event()
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-exit-pending"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-exit-pending",
        token_id="no-token-exit-pending",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.80"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.19"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.80"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-ordinary-exit-pending",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-exit-pending",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.80"),
            edge=Decimal("0.20"),
            ev_net=Decimal("0.19"),
            forecast_snapshot_id="forecast-1",
            decision_reason="same_day_prediction_outside_range_no",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.80"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(
            open_position_token_ids={"no-token-exit-pending"},
            open_position_sizes_by_token={"no-token-exit-pending": Decimal("20")},
            ordinary_open_position_sizes_by_token={"no-token-exit-pending": Decimal("20")},
            open_exit_order_token_ids={"no-token-exit-pending"},
        ),
        risk=TemperatureRiskConfig(order_shares=Decimal("50")),
        execution=TemperatureExecutionConfig(buy_no=True),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot(),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime.now(UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "buy_no_exit_pending"


def test_temperature_risk_policy_sizes_same_day_breakout_buy_no_at_configured_breakout_size() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-breakout"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-breakout",
        token_id="no-token-breakout",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.90"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.09"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.90"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-breakout-size-cap",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-breakout",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.90"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.09"),
            forecast_snapshot_id="forecast-1",
            decision_reason="official_new_high_invalidated_lower_exact_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.90"),
    )
    snapshot = _snapshot_with_provider_alignment("station_name_aligned").model_copy(
        update={
            "official_observation": OfficialObservationSnapshot(
                observation_id="obs-breakout",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                observed_high_c=Decimal("21"),
                observed_high_bucket_c=21,
                latest_observed_temp_c=Decimal("21"),
                latest_observed_bucket_c=21,
                new_high_detected=True,
                new_high_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
            )
        }
    )

    no_inventory = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("23"),
            max_order_notional_usd=Decimal("30"),
            max_bucket_notional_usd=Decimal("100"),
            max_event_notional_usd=Decimal("100"),
            max_city_day_notional_usd=Decimal("100"),
            max_global_notional_usd=Decimal("100"),
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=snapshot,
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 13, tzinfo=UTC),
    )

    assert len(no_inventory.approved) == 1
    assert no_inventory.approved[0].decision.proposed_size == Decimal("23.000000")

    with_inventory = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(
            open_position_token_ids={"no-token-breakout"},
            open_position_sizes_by_token={"no-token-breakout": Decimal("10")},
            ordinary_open_position_sizes_by_token={"no-token-breakout": Decimal("10")},
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("23"),
            max_order_notional_usd=Decimal("30"),
            max_bucket_notional_usd=Decimal("100"),
            max_event_notional_usd=Decimal("100"),
            max_city_day_notional_usd=Decimal("100"),
            max_global_notional_usd=Decimal("100"),
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=snapshot,
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 13, tzinfo=UTC),
    )

    assert len(with_inventory.approved) == 1
    assert with_inventory.approved[0].decision.proposed_size == Decimal("23.000000")

    larger_inventory = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(
            open_position_token_ids={"no-token-breakout"},
            open_position_sizes_by_token={"no-token-breakout": Decimal("20")},
            breakout_open_position_sizes_by_token={"no-token-breakout": Decimal("20")},
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("23"),
            max_order_notional_usd=Decimal("30"),
            max_bucket_notional_usd=Decimal("100"),
            max_event_notional_usd=Decimal("100"),
            max_city_day_notional_usd=Decimal("100"),
            max_global_notional_usd=Decimal("100"),
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=snapshot,
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 13, tzinfo=UTC),
    )

    assert larger_inventory.approved == []
    assert larger_inventory.rejected[0].reason == "buy_no_size_limit_reached"


def test_temperature_risk_policy_rejects_same_day_breakout_buy_no_without_breakout_size() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[0].model_copy(update={"token_id": "no-token-breakout"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-breakout",
        token_id="no-token-breakout",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.90"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.09"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.90"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-breakout-size-missing",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-breakout",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.90"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.09"),
            forecast_snapshot_id="forecast-1",
            decision_reason="official_new_high_invalidated_lower_exact_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.90"),
    )

    result = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=_snapshot_with_provider_alignment("station_name_aligned").model_copy(
            update={
                "official_observation": OfficialObservationSnapshot(
                    observation_id="obs-breakout-missing-size",
                    source_name="wunderground.com",
                    status="success",
                    target_date=event.target_date,
                    fetched_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                    observed_high_c=Decimal("21"),
                    observed_high_bucket_c=21,
                    latest_observed_temp_c=Decimal("21"),
                    latest_observed_bucket_c=21,
                    new_high_detected=True,
                    new_high_at=datetime(2026, 4, 2, 13, tzinfo=UTC),
                )
            }
        ),
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 13, tzinfo=UTC),
    )

    assert result.approved == []
    assert result.rejected[0].reason == "breakout_order_shares_not_configured"


def test_temperature_risk_policy_rejects_pullback_breakout_buy_no_after_retirement() -> None:
    event = _event().model_copy(update={"target_date": date(2026, 4, 2)})
    bucket = event.buckets[2].model_copy(update={"token_id": "no-token-pullback"})
    fair_value = BucketFairValue(
        pricing_id="pricing-no-token-pullback",
        token_id="no-token-pullback",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.90"),
        exit_price_target=Decimal("0.99"),
        ev_net_entry=Decimal("0.09"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.90"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    envelope = CandidateEnvelope(
        candidate=TradeCandidate(
            candidate_id="cand-pullback-size-fixed",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id="no-token-pullback",
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=Decimal("0.90"),
            edge=Decimal("0.10"),
            ev_net=Decimal("0.09"),
            forecast_snapshot_id="forecast-1",
            decision_reason="official_first_pullback_invalidated_higher_bucket",
        ),
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=2,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.90"),
    )
    snapshot = _snapshot_with_provider_alignment("station_name_aligned").model_copy(
        update={
            "official_observation": OfficialObservationSnapshot(
                observation_id="obs-pullback",
                source_name="wunderground.com",
                status="success",
                target_date=event.target_date,
                fetched_at=datetime(2026, 4, 2, 15, tzinfo=UTC),
                observed_high_c=Decimal("21"),
                observed_high_bucket_c=21,
                latest_observed_temp_c=Decimal("20"),
                latest_observed_bucket_c=20,
                first_pullback_seen=True,
                first_pullback_at=datetime(2026, 4, 2, 15, tzinfo=UTC),
            )
        }
    )

    configured = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("7"),
            pullback_order_shares=Decimal("11"),
            max_order_notional_usd=Decimal("20"),
            max_bucket_notional_usd=Decimal("100"),
            max_event_notional_usd=Decimal("100"),
            max_city_day_notional_usd=Decimal("100"),
            max_global_notional_usd=Decimal("100"),
        ),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=snapshot,
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 15, tzinfo=UTC),
    )

    unconfigured = TemperatureRiskPolicyService().evaluate_candidates(
        candidates=[envelope],
        exposure=TemperatureExposureSnapshot(),
        risk=TemperatureRiskConfig(order_shares=Decimal("7")),
        execution=TemperatureExecutionConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs", "icon"]),
        forecast_snapshot=snapshot,
        kill_switch=TemperatureKillSwitchState(),
        now=datetime(2026, 4, 2, 15, tzinfo=UTC),
    )

    assert configured.approved == []
    assert configured.rejected[0].reason == "pullback_breakout_retired"
    assert unconfigured.approved == []
    assert unconfigured.rejected[0].reason == "pullback_breakout_retired"
