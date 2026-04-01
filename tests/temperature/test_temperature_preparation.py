from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast import ForecastProviderRegistry, TemperatureForecastPipelineService
from pm_path_arb.temperature.models import (
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureCityProfile,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.orchestration import TemperatureForecastCycleBuilder
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureBucketShape,
    TemperatureMarketState,
    TemperatureMetric,
)


class StaticOpenMeteoProvider:
    provider_id = "open_meteo"
    provider_kind = ProviderKind.PRIMARY

    def fetch(self, request):
        now = datetime.now(UTC)
        return ProviderForecast(
            provider_forecast_id=f"open_meteo:{request.city_key}:{request.target_date.isoformat()}",
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="Open-Meteo",
            status=ProviderStatus.SUCCESS,
            lifecycle_state=ForecastLifecycleState.NORMALIZED,
            provider_timestamp=now,
            fetched_at=now,
            high_c=Decimal("21.4"),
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


def test_temperature_forecast_cycle_builder_creates_cycle_input_from_city_and_event() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([StaticOpenMeteoProvider()])
    )
    builder = TemperatureForecastCycleBuilder(forecast_service=service)
    now = datetime.now(UTC)

    cycle_input = builder.build_cycle_input(
        event=_event(),
        city=_city(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        remaining_t1_cycles=3,
    )

    assert cycle_input.event.market_event_id == "event-1"
    assert cycle_input.forecast_snapshot.city_key == "london"
    assert cycle_input.forecast_snapshot.providers[0].high_c == Decimal("21.4")
    assert cycle_input.distribution.support_min_c <= 21 <= cycle_input.distribution.support_max_c
    assert cycle_input.remaining_t1_cycles == 3
