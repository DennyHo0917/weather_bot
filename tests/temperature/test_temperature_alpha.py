from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pm_path_arb.temperature.alpha import (
    TemperatureAlphaFeatureExtractor,
    TemperatureAlphaScoringService,
    TemperatureAlphaService,
)
from pm_path_arb.temperature.config import TemperatureAlphaConfig
from pm_path_arb.temperature.models import (
    BucketFairValue,
    ForecastSnapshot,
    HourlyTemperaturePoint,
    OfficialObservationSnapshot,
    PricingExplanation,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureCityProfile,
    TemperatureDistribution,
)
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.types import (
    ProviderKind,
    ProviderStatus,
    TemperatureAlphaStatus,
    TemperatureBucketShape,
    TemperatureMetric,
)


def _provider(
    provider_id: str,
    high_c: str,
    *,
    fetched_at: datetime,
    hour_offset: int = 12,
    hourly_high_c: str | None = None,
    metadata: dict[str, object] | None = None,
) -> ProviderForecast:
    hourly_points = []
    if hourly_high_c is not None:
        hourly_points = [
            HourlyTemperaturePoint(
                ts_utc=fetched_at.replace(hour=hour_offset, minute=0, second=0, microsecond=0),
                temp_c=Decimal(hourly_high_c),
            )
        ]
    return ProviderForecast(
        provider_forecast_id=f"{provider_id}-forecast",
        provider_id=provider_id,
        provider_kind=ProviderKind.PRIMARY,
        provider_name=provider_id,
        status=ProviderStatus.SUCCESS,
        provider_timestamp=fetched_at - timedelta(minutes=30),
        fetched_at=fetched_at,
        high_c=Decimal(high_c),
        hourly_points=hourly_points,
        metadata={"family": f"{provider_id}_family", **(metadata or {})},
    )


def _event() -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="london-high-apr-1",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="token-a",
                condition_id="cond-1",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.38"),
                best_ask=Decimal("0.40"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-2",
                token_id="token-b",
                condition_id="cond-2",
                raw_label="19C",
                bucket_label="19C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("19"),
                upper_bound_c=Decimal("19"),
                best_bid=Decimal("0.38"),
                best_ask=Decimal("0.44"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )


def _snapshot(now: datetime) -> ForecastSnapshot:
    rich_metadata = {
        "wind_speed_avg": Decimal("9"),
        "wind_speed_max": Decimal("14"),
        "wind_gust_max": Decimal("20"),
        "wind_speed_morning_avg": Decimal("8"),
        "wind_speed_afternoon_avg": Decimal("17"),
        "humidity_avg": Decimal("68"),
        "humidity_max": Decimal("83"),
        "humidity_morning_avg": Decimal("62"),
        "humidity_afternoon_avg": Decimal("74"),
        "dew_point_avg_c": Decimal("12"),
        "dew_point_max_c": Decimal("14"),
        "cloud_cover_avg": Decimal("44"),
        "cloud_cover_max": Decimal("72"),
        "cloud_cover_afternoon_avg": Decimal("66"),
        "precip_probability_max": Decimal("48"),
        "precip_probability_afternoon_max": Decimal("42"),
        "precip_amount_sum": Decimal("0.8"),
        "pressure_avg": Decimal("1014.5"),
        "pressure_trend_3h": Decimal("0.9"),
    }
    return ForecastSnapshot(
        forecast_snapshot_id="snapshot-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[
            _provider("open_meteo", "18", fetched_at=now, hourly_high_c="18", metadata=rich_metadata),
            _provider("noaa_gfs", "19", fetched_at=now, hourly_high_c="19", metadata=rich_metadata),
            _provider("icon", "20", fetched_at=now, hourly_high_c="20", metadata=rich_metadata),
        ],
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.8"),
    )


def _distribution(now: datetime) -> TemperatureDistribution:
    return TemperatureDistribution(
        distribution_id="dist-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={
            18: Decimal("0.2"),
            19: Decimal("0.5"),
            20: Decimal("0.3"),
        },
        support_min_c=18,
        support_max_c=20,
        generated_at=now,
    )


def test_alpha_feature_extractor_builds_baseline_feature_vector() -> None:
    now = datetime(2026, 4, 1, 8, 0, tzinfo=UTC)
    extractor = TemperatureAlphaFeatureExtractor()
    feature_vector = extractor.build(
        event=_event(),
        forecast_snapshot=_snapshot(now),
        baseline_distribution=_distribution(now),
        city_profile=TemperatureCityProfile(
            city_key="london",
            display_name="London",
            timezone="Europe/London",
            latitude=51.5072,
            longitude=-0.1276,
        ),
        generated_at=now,
    )

    assert feature_vector.mu_base_c == Decimal("19.1")
    assert feature_vector.provider_count == 3
    assert feature_vector.provider_family_count == 3
    assert feature_vector.hourly_implied_high_c == Decimal("20")
    assert feature_vector.sunset_local_hour is not None
    assert feature_vector.daylight_minutes is not None
    assert feature_vector.feature_coverage_ratio > Decimal("0")


def test_alpha_service_returns_disabled_result_without_mutating_distribution() -> None:
    now = datetime(2026, 4, 1, 8, 0, tzinfo=UTC)
    service = TemperatureAlphaService()
    result = service.build(
        event=_event(),
        forecast_snapshot=_snapshot(now),
        baseline_distribution=_distribution(now),
        city_profile=TemperatureCityProfile(
            city_key="london",
            display_name="London",
            timezone="Europe/London",
            latitude=51.5072,
            longitude=-0.1276,
        ),
        alpha_config=TemperatureAlphaConfig(enabled=False),
        generated_at=now,
    )

    assert result.alpha_status is TemperatureAlphaStatus.DISABLED
    assert result.corrected_distribution.probabilities_by_temp_c == _distribution(now).probabilities_by_temp_c
    assert result.fallback_reason == "alpha_disabled"


def test_alpha_service_activates_and_builds_corrected_distribution() -> None:
    now = datetime(2026, 4, 1, 8, 0, tzinfo=UTC)
    service = TemperatureAlphaService()
    result = service.build(
        event=_event(),
        forecast_snapshot=_snapshot(now),
        baseline_distribution=_distribution(now),
        city_profile=TemperatureCityProfile(
            city_key="london",
            display_name="London",
            timezone="Europe/London",
            latitude=51.5072,
            longitude=-0.1276,
        ),
        alpha_config=TemperatureAlphaConfig(enabled=True),
        generated_at=now,
    )

    assert result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
    assert result.correction.delta_mu != Decimal("0")
    assert result.adjustment.sigma_multiplier > Decimal("1")
    assert result.corrected_distribution.probabilities_by_temp_c != _distribution(now).probabilities_by_temp_c
    assert result.fallback_reason is None


def test_alpha_scoring_service_ranks_tighter_book_ahead_of_wider_book() -> None:
    now = datetime(2026, 4, 1, 8, 0, tzinfo=UTC)
    service = TemperatureAlphaService()
    result = service.build(
        event=_event(),
        forecast_snapshot=_snapshot(now),
        baseline_distribution=_distribution(now),
        alpha_config=TemperatureAlphaConfig(enabled=False),
        generated_at=now,
    )
    scored = TemperatureAlphaScoringService().score_event(
        event=_event(),
        fair_values=[
            BucketFairValue(
                pricing_id="pricing-a",
                token_id="token-a",
                bucket_probability=Decimal("0.40"),
                fair_value=Decimal("0.40"),
                entry_price_target=Decimal("0.35"),
                exit_price_target=Decimal("0.45"),
                ev_net_entry=Decimal("0.06"),
                ev_net_exit=Decimal("0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo", "noaa_gfs", "icon"],
                    fee_cost=Decimal("0.01"),
                    fill_penalty=Decimal("0.01"),
                    stale_penalty=Decimal("0.00"),
                ),
            ),
            BucketFairValue(
                pricing_id="pricing-b",
                token_id="token-b",
                bucket_probability=Decimal("0.40"),
                fair_value=Decimal("0.40"),
                entry_price_target=Decimal("0.35"),
                exit_price_target=Decimal("0.45"),
                ev_net_entry=Decimal("0.06"),
                ev_net_exit=Decimal("0.01"),
                explanation=PricingExplanation(
                    provider_ids=["open_meteo", "noaa_gfs", "icon"],
                    fee_cost=Decimal("0.01"),
                    fill_penalty=Decimal("0.01"),
                    stale_penalty=Decimal("0.00"),
                ),
            ),
        ],
        estimate=result.estimate,
        forecast_snapshot=_snapshot(now),
        created_at=now,
    )

    assert [item.token_id for item in scored] == ["token-a", "token-b"]
    assert scored[0].rank_within_event == 1
    assert scored[1].rank_within_event == 2


def test_alpha_scoring_service_uses_only_official_pullback_for_observed_bucket_bonus() -> None:
    now = datetime(2026, 4, 1, 14, 0, tzinfo=UTC)
    snapshot = _snapshot(now).model_copy(
        update={
            "official_observation": OfficialObservationSnapshot(
                observation_id="obs-1",
                source_name="wunderground.com",
                target_date=date(2026, 4, 1),
                fetched_at=now,
                observed_high_c=Decimal("19.0"),
                observed_high_bucket_c=19,
                first_pullback_seen=True,
                observation_finalized=True,
            ),
            "providers": [
                _provider(
                    "open_meteo",
                    "19",
                    fetched_at=now,
                    metadata={"timezone": "Europe/London"},
                ).model_copy(
                    update={
                        "hourly_points": [
                            HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 1, 12, 0, tzinfo=UTC), temp_c=Decimal("18.5")),
                            HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 1, 13, 0, tzinfo=UTC), temp_c=Decimal("19.0")),
                            HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 1, 14, 0, tzinfo=UTC), temp_c=Decimal("18.6")),
                        ],
                    }
                ),
                _provider(
                    "noaa_gfs",
                    "19",
                    fetched_at=now,
                    metadata={"timezone": "Europe/London"},
                ).model_copy(
                    update={
                        "hourly_points": [
                            HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 1, 12, 0, tzinfo=UTC), temp_c=Decimal("18.6")),
                            HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 1, 13, 0, tzinfo=UTC), temp_c=Decimal("19.1")),
                            HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 1, 14, 0, tzinfo=UTC), temp_c=Decimal("18.7")),
                        ],
                    }
                ),
            ],
        }
    )
    service = TemperatureAlphaService()
    result = service.build(
        event=_event(),
        forecast_snapshot=snapshot,
        baseline_distribution=_distribution(now),
        alpha_config=TemperatureAlphaConfig(enabled=False),
        generated_at=now,
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-a",
            token_id="token-a",
            bucket_probability=Decimal("0.40"),
            fair_value=Decimal("0.40"),
            entry_price_target=Decimal("0.35"),
            exit_price_target=Decimal("0.45"),
            ev_net_entry=Decimal("0.06"),
            ev_net_exit=Decimal("0.01"),
            explanation=PricingExplanation(provider_ids=["open_meteo", "noaa_gfs"], fee_cost=Decimal("0.01"), fill_penalty=Decimal("0.01"), stale_penalty=Decimal("0.00")),
        ),
        BucketFairValue(
            pricing_id="pricing-b",
            token_id="token-b",
            bucket_probability=Decimal("0.40"),
            fair_value=Decimal("0.40"),
            entry_price_target=Decimal("0.35"),
            exit_price_target=Decimal("0.45"),
            ev_net_entry=Decimal("0.06"),
            ev_net_exit=Decimal("0.01"),
            explanation=PricingExplanation(provider_ids=["open_meteo", "noaa_gfs"], fee_cost=Decimal("0.01"), fill_penalty=Decimal("0.01"), stale_penalty=Decimal("0.00")),
        ),
    ]
    scored = TemperatureAlphaScoringService().score_event(
        event=_event(),
        fair_values=fair_values,
        estimate=result.estimate,
        forecast_snapshot=snapshot,
        created_at=now,
    )

    observed_bucket_score = next(score for score in scored if score.token_id == "token-b")
    non_observed_bucket_score = next(score for score in scored if score.token_id == "token-a")

    assert [score.token_id for score in scored] == ["token-b", "token-a"]
    assert observed_bucket_score.observation_pullback_sources == 1
    assert observed_bucket_score.observation_score_multiplier == Decimal("1.40")
    assert non_observed_bucket_score.observation_score_multiplier == Decimal("1")


def test_alpha_scoring_service_matches_observed_fahrenheit_dual_bucket() -> None:
    now = datetime(2026, 4, 1, 14, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-sf-alpha",
        city_key="San Francisco",
        display_name="San Francisco",
        timezone="America/Los_Angeles",
        target_date=date(2026, 4, 1),
        event_id="evt-sf-alpha",
        event_slug="sf-high-apr-1",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-56-57",
                token_id="token-56-57",
                condition_id="cond-56-57",
                raw_label="56F to 57F",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("56"),
                upper_bound_ref=Decimal("57"),
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.38"),
                best_ask=Decimal("0.40"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-58-59",
                token_id="token-58-59",
                condition_id="cond-58-59",
                raw_label="58F to 59F",
                bucket_label="14C to 15C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("58"),
                upper_bound_ref=Decimal("59"),
                lower_bound_c=Decimal("14"),
                upper_bound_c=Decimal("15"),
                best_bid=Decimal("0.38"),
                best_ask=Decimal("0.44"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    snapshot = _snapshot(now).model_copy(
        update={
            "official_observation": OfficialObservationSnapshot(
                observation_id="obs-f-dual-bucket",
                source_name="wunderground.com",
                target_date=date(2026, 4, 1),
                fetched_at=now,
                reference_unit="F",
                observed_high_c=Decimal("13.889"),
                observed_high_ref=Decimal("57"),
                observed_high_bucket_c=14,
                observation_finalized=True,
            )
        }
    )
    result = TemperatureAlphaService().build(
        event=event,
        forecast_snapshot=snapshot,
        baseline_distribution=_distribution(now),
        alpha_config=TemperatureAlphaConfig(enabled=False),
        generated_at=now,
    )
    fair_values = [
        BucketFairValue(
            pricing_id="pricing-56-57",
            token_id="token-56-57",
            bucket_probability=Decimal("0.40"),
            fair_value=Decimal("0.40"),
            entry_price_target=Decimal("0.35"),
            exit_price_target=Decimal("0.45"),
            ev_net_entry=Decimal("0.06"),
            ev_net_exit=Decimal("0.01"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0.01"),
                fill_penalty=Decimal("0.01"),
                stale_penalty=Decimal("0.00"),
            ),
        ),
        BucketFairValue(
            pricing_id="pricing-58-59",
            token_id="token-58-59",
            bucket_probability=Decimal("0.40"),
            fair_value=Decimal("0.40"),
            entry_price_target=Decimal("0.35"),
            exit_price_target=Decimal("0.45"),
            ev_net_entry=Decimal("0.06"),
            ev_net_exit=Decimal("0.01"),
            explanation=PricingExplanation(
                provider_ids=["open_meteo"],
                fee_cost=Decimal("0.01"),
                fill_penalty=Decimal("0.01"),
                stale_penalty=Decimal("0.00"),
            ),
        ),
    ]

    scored = TemperatureAlphaScoringService().score_event(
        event=event,
        fair_values=fair_values,
        estimate=result.estimate,
        forecast_snapshot=snapshot,
        created_at=now,
    )

    observed_bucket_score = next(score for score in scored if score.token_id == "token-56-57")
    non_observed_bucket_score = next(score for score in scored if score.token_id == "token-58-59")

    assert observed_bucket_score.observation_score_multiplier == Decimal("1.20")
    assert non_observed_bucket_score.observation_score_multiplier == Decimal("1")
