from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.models import (
    DecisionLogRecord,
    PricingExplanation,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
)
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.types import TemperatureBucketShape, TemperatureMetric


def test_temperature_bucket_market_validates_exact_bounds() -> None:
    with pytest.raises(ValueError):
        TemperatureBucketMarket(
            bucket_market_id="bucket-1",
            token_id="token-1",
            condition_id="condition-1",
            raw_label="30C",
            bucket_label="30C",
            bucket_shape=TemperatureBucketShape.EXACT,
            lower_bound_c=Decimal("29"),
            upper_bound_c=Decimal("30"),
            tick_size=Decimal("0.01"),
            min_order_size=Decimal("1"),
        )


def test_temperature_distribution_requires_normalized_probability_mass() -> None:
    with pytest.raises(ValueError):
        TemperatureDistribution(
            distribution_id="dist-1",
            city_key="shanghai",
            target_date=date(2026, 3, 31),
            probabilities_by_temp_c={28: Decimal("0.4"), 29: Decimal("0.4")},
            support_min_c=28,
            support_max_c=29,
            generated_at=datetime.now(UTC),
        )


def test_decision_log_record_requires_standard_payload_keys() -> None:
    with pytest.raises(ValueError):
        DecisionLogRecord(
            run_id="run-1",
            entity_type="candidate",
            entity_id="cand-1",
            decision_type="candidate_priced",
            inputs_hash="abc123",
            decision_payload={"inputs": {}, "outputs": {}},
            created_at=datetime.now(UTC),
        )


def test_temperature_market_event_accepts_normalized_bucket_and_resolution_source() -> None:
    event = TemperatureMarketEvent(
        market_event_id="market-event-1",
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
            station_id="STN-1",
        ),
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="token-1",
                condition_id="condition-1",
                raw_label="20C to 21C",
                bucket_label="20C to 21C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                lower_bound_c=Decimal("20"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.22"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )

    assert event.metric is TemperatureMetric.DAILY_HIGH
    assert event.buckets[0].bucket_shape is TemperatureBucketShape.BOUNDED


def test_temperature_bucket_market_accepts_fahrenheit_bounded_bucket_with_collapsed_celsius_bounds() -> None:
    bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-72-73",
        token_id="token-72-73",
        condition_id="condition-72-73",
        raw_label="72F to 73F",
        bucket_label="22C",
        bucket_shape=TemperatureBucketShape.BOUNDED,
        reference_unit="F",
        lower_bound_ref=Decimal("72"),
        upper_bound_ref=Decimal("73"),
        lower_bound_c=Decimal("22"),
        upper_bound_c=Decimal("22"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )

    assert bucket.bucket_shape is TemperatureBucketShape.BOUNDED
    assert bucket.integer_bounds(unit="F") == (72, 73)
    assert bucket.integer_bounds(unit="C") == (22, 22)


def test_pricing_explanation_uses_phase_one_formula_version() -> None:
    explanation = PricingExplanation(
        provider_ids=["open_meteo", "noaa_gfs", "icon"],
        fee_cost=Decimal("0.01"),
        fill_penalty=Decimal("0.01"),
        stale_penalty=Decimal("0.00"),
    )

    assert explanation.formula_version == "phase_1"
