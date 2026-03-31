from datetime import datetime, timezone
from decimal import Decimal

from pm_path_arb.config.models import TradingConfig
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot
from pm_path_arb.weather.models import (
    CityResolutionResult,
    CityScheduleDayState,
    ResolvedCity,
    TemperatureReference,
    TemperatureBucket,
    WeatherMarketSpec,
    WeatherOrderAction,
)
from pm_path_arb.weather.service import WeatherTradingService
from pm_path_arb.weather.signals import TemperatureSignalService
from pm_path_arb.weather.state import FileCityScheduleStore


class _FakeTradingClient:
    def get_balance_allowance(self, *, asset_type: str):
        assert asset_type == "COLLATERAL"
        return {"available": "100"}


class _RawUnitsTradingClient:
    def get_balance_allowance(self, *, asset_type: str):
        assert asset_type == "COLLATERAL"
        return {
            "balance": "105305134",
            "allowances": {"0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E": "1"},
        }


class _FakePortfolioService:
    def snapshot(self, **kwargs):
        del kwargs
        return LivePortfolioSnapshot(
            funder_address="0x2222222222222222222222222222222222222222",
            api_credentials_loaded=True,
            total_value_usd=Decimal("100"),
            current_positions=[],
            closed_positions=[],
            recent_activity=[],
            open_orders=[],
            generated_at=datetime(2026, 3, 24, tzinfo=timezone.utc),
        )


class _FakeResolutionService:
    def __init__(self, results):
        self._results = results

    def resolve_many(self, _cities):
        return self._results


class _FakeDiscoveryService:
    def __init__(self, specs):
        self._specs = specs

    def discover(self, *, cities, as_of=None):
        del cities, as_of
        return self._specs


class _FakeTemperatureProvider:
    def __init__(self, reference: TemperatureReference) -> None:
        self.reference = reference
        self.calls = 0
        self.source_urls: list[str | None] = []

    def fetch_daily_high(self, *, city: ResolvedCity, target_date, source_url=None):
        del city, target_date
        self.calls += 1
        self.source_urls.append(source_url)
        return self.reference


class _FakeOrderManager:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, **kwargs):
        self.calls += 1
        signal = kwargs["signal"]
        city = kwargs["city"]
        spec = kwargs["spec"]
        return [
            WeatherOrderAction(
                action="would_create_order",
                city_key=city.city_key,
                token_id=spec.buckets[0].token_id,
                condition_id=spec.buckets[0].condition_id,
                target_bucket_value=signal.target_bucket_values[0],
                price=Decimal("0.21"),
                size=signal.shares_per_bucket,
            )
        ]


class _SequencedPortfolioService:
    def __init__(self) -> None:
        self.calls = 0

    def snapshot(self, **kwargs):
        del kwargs
        self.calls += 1
        return LivePortfolioSnapshot(
            funder_address="0x2222222222222222222222222222222222222222",
            api_credentials_loaded=True,
            total_value_usd=Decimal("100"),
            current_positions=[],
            closed_positions=[],
            recent_activity=[],
            open_orders=[{"id": f"order-{self.calls}", "asset_id": f"asset-{self.calls}", "price": "0.10", "size": "1"}],
            generated_at=datetime(2026, 3, 24, tzinfo=timezone.utc),
        )


class _CountingTradingClient:
    def __init__(self, balances: list[str]) -> None:
        self._balances = balances
        self.calls = 0

    def get_balance_allowance(self, *, asset_type: str):
        assert asset_type == "COLLATERAL"
        index = min(self.calls, len(self._balances) - 1)
        self.calls += 1
        return {"available": self._balances[index]}


class _RecordingOrderManager:
    def __init__(self) -> None:
        self.snapshot_order_ids: list[str] = []

    def execute(self, **kwargs):
        snapshot = kwargs["snapshot"]
        self.snapshot_order_ids.append(str(snapshot.open_orders[0]["id"]))
        return []


def _resolved_city(timezone_name: str = "UTC") -> ResolvedCity:
    return ResolvedCity(
        city_key="San Francisco",
        requested_name="San Francisco",
        display_name="San Francisco, California, United States",
        timezone=timezone_name,
        latitude=37.77493,
        longitude=-122.41942,
        country_code="US",
        country="United States",
        admin1="California",
        reference_unit="F",
        wunderground_url="https://www.wunderground.com/weather/37.77493,-122.41942",
        market_terms=("san francisco",),
    )


def _reference() -> TemperatureReference:
    return TemperatureReference(
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        source_url="https://www.wunderground.com/history/daily/us/ca/KSFO",
        source_unit="F",
        high_f=Decimal("52"),
        high_c=Decimal("11.111"),
        fetched_at=datetime(2026, 3, 24, 2, tzinfo=timezone.utc),
    )


def _interval_reference() -> TemperatureReference:
    return TemperatureReference(
        target_date=datetime(2026, 3, 26, tzinfo=timezone.utc).date(),
        source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
        source_unit="F",
        high_f=Decimal("62"),
        high_c=Decimal("16.667"),
        hourly_source_url="https://www.wunderground.com/hourly/cn/shanghai/ZSPD/date/2026-03-26",
        hourly_high_f=Decimal("61"),
        hourly_high_c=Decimal("16.111"),
        fetched_at=datetime(2026, 3, 26, 2, tzinfo=timezone.utc),
    )


def _point_reference() -> TemperatureReference:
    return TemperatureReference(
        target_date=datetime(2026, 3, 27, tzinfo=timezone.utc).date(),
        source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
        source_unit="F",
        high_f=Decimal("59"),
        high_c=Decimal("15.000"),
        hourly_source_url="https://www.wunderground.com/hourly/cn/shanghai/ZSPD/date/2026-03-27",
        hourly_high_f=Decimal("59"),
        hourly_high_c=Decimal("15.000"),
        fetched_at=datetime(2026, 3, 27, 2, tzinfo=timezone.utc),
    )


def _weighted_reference() -> TemperatureReference:
    return TemperatureReference(
        target_date=datetime(2026, 3, 27, tzinfo=timezone.utc).date(),
        source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
        source_unit="F",
        high_f=Decimal("54"),
        high_c=Decimal("12.222"),
        hourly_source_url="https://www.wunderground.com/hourly/gb/london/EGLC/date/2026-03-27",
        hourly_high_f=Decimal("53"),
        hourly_high_c=Decimal("11.667"),
        fetched_at=datetime(2026, 3, 27, 2, tzinfo=timezone.utc),
    )


def _spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        event_id="event-sf",
        event_slug="sf-temp-2026-03-24",
        source_url="https://www.wunderground.com/history/daily/us/ca/KSFO",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond",
                token_id="tok-11-yes",
                question="Will the high temperature in San Francisco be 11C?",
                bucket_values=(11,),
            ),
            TemperatureBucket(
                condition_id="0xcond-2",
                token_id="tok-12-yes",
                question="Will the high temperature in San Francisco be 12C?",
                bucket_values=(12,),
            ),
        ],
    )


def _interval_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 26, tzinfo=timezone.utc).date(),
        event_id="event-sf-interval",
        event_slug="sf-temp-interval-2026-03-26",
        source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-16",
                token_id="tok-16-yes",
                question="Will the high temperature be 16C?",
                bucket_values=(16,),
            ),
            TemperatureBucket(
                condition_id="0xcond-17",
                token_id="tok-17-yes",
                question="Will the high temperature be 17C?",
                bucket_values=(17,),
            ),
        ],
    )


def _weighted_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 27, tzinfo=timezone.utc).date(),
        event_id="event-sf-weighted",
        event_slug="sf-temp-weighted-2026-03-27",
        source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-11",
                token_id="tok-11-yes",
                question="Will the high temperature be 11C?",
                bucket_values=(11,),
                best_bid=Decimal("0.19"),
                best_ask=Decimal("0.20"),
            ),
            TemperatureBucket(
                condition_id="0xcond-12",
                token_id="tok-12-yes",
                question="Will the high temperature be 12C?",
                bucket_values=(12,),
                best_bid=Decimal("0.54"),
                best_ask=Decimal("0.55"),
            ),
            TemperatureBucket(
                condition_id="0xcond-13",
                token_id="tok-13-yes",
                question="Will the high temperature be 13C?",
                bucket_values=(13,),
                best_bid=Decimal("0.21"),
                best_ask=Decimal("0.23"),
            ),
        ],
    )


def _point_weighted_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 27, tzinfo=timezone.utc).date(),
        event_id="event-sf-point-weighted",
        event_slug="sf-temp-point-weighted-2026-03-27",
        source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-15",
                token_id="tok-15-yes",
                question="Will the high temperature be 15C?",
                bucket_values=(15,),
                best_bid=Decimal("0.07"),
                best_ask=Decimal("0.11"),
            ),
            TemperatureBucket(
                condition_id="0xcond-16",
                token_id="tok-16-yes",
                question="Will the high temperature be 16C?",
                bucket_values=(16,),
                best_bid=Decimal("0.75"),
                best_ask=Decimal("0.78"),
            ),
            TemperatureBucket(
                condition_id="0xcond-17",
                token_id="tok-17-yes",
                question="Will the high temperature be 17C?",
                bucket_values=(17,),
                best_bid=Decimal("0.15"),
                best_ask=Decimal("0.18"),
            ),
        ],
    )


def _fahrenheit_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        event_id="event-sf-f",
        event_slug="sf-temp-f-2026-03-24",
        source_url="https://www.wunderground.com/history/daily/us/ca/KSFO",
        unit="F",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-f",
                token_id="tok-52-53f-yes",
                question="Will the highest temperature in San Francisco be between 52-53°F on March 24?",
                bucket_values=(52, 53),
                lower_bound_c=Decimal("52"),
                upper_bound_c=Decimal("53"),
            )
        ],
    )


def _service(
    tmp_path,
    *,
    city: ResolvedCity,
    resolution_status="resolved",
    spec: WeatherMarketSpec | None = None,
    reference: TemperatureReference | None = None,
    trading_client=None,
) -> tuple[WeatherTradingService, _FakeTemperatureProvider, _FakeOrderManager]:
    temperature_provider = _FakeTemperatureProvider(reference or _reference())
    order_manager = _FakeOrderManager()
    service = WeatherTradingService(
        trading_config=TradingConfig(
            target_cities=[city.requested_name],
            local_order_time=datetime(2026, 3, 24, 2, tzinfo=timezone.utc).time(),
            shares_per_bucket="10",
            order_check_interval_minutes=10,
            redeem_check_interval_minutes=30,
            city_schedule_state_json=str(tmp_path / "schedule.json"),
        ),
        portfolio_service=_FakePortfolioService(),
        trading_client=trading_client or _FakeTradingClient(),
        city_resolution_service=_FakeResolutionService(
            [CityResolutionResult(requested_name=city.requested_name, status=resolution_status, city=city)]
        ),
        schedule_store=FileCityScheduleStore(tmp_path / "schedule.json"),
        discovery_service=_FakeDiscoveryService([spec or _spec()]),
        temperature_provider=temperature_provider,
        signal_service=TemperatureSignalService(),
        order_manager=order_manager,
    )
    return service, temperature_provider, order_manager


def test_weather_service_scales_raw_collateral_balance_to_usdc(tmp_path) -> None:
    service, _, _ = _service(
        tmp_path,
        city=_resolved_city("UTC"),
        trading_client=_RawUnitsTradingClient(),
    )

    assert service.available_balance_usd() == Decimal("105.305134")


def test_weather_service_refreshes_live_snapshot_between_cities(tmp_path, monkeypatch) -> None:
    city_one = _resolved_city("UTC")
    city_two = _resolved_city("UTC").model_copy(update={"city_key": "London", "requested_name": "London"})
    portfolio_service = _SequencedPortfolioService()
    order_manager = _RecordingOrderManager()
    service = WeatherTradingService(
        trading_config=TradingConfig(
            target_cities=[city_one.requested_name, city_two.requested_name],
            local_order_time=datetime(2026, 3, 24, 2, tzinfo=timezone.utc).time(),
            shares_per_bucket="10",
            order_check_interval_minutes=10,
            redeem_check_interval_minutes=30,
            city_schedule_state_json=str(tmp_path / "schedule.json"),
        ),
        portfolio_service=portfolio_service,
        trading_client=_CountingTradingClient(["100", "100", "100", "100"]),
        city_resolution_service=_FakeResolutionService(
            [
                CityResolutionResult(requested_name=city_one.requested_name, status="resolved", city=city_one),
                CityResolutionResult(requested_name=city_two.requested_name, status="resolved", city=city_two),
            ]
        ),
        schedule_store=FileCityScheduleStore(tmp_path / "schedule.json"),
        discovery_service=_FakeDiscoveryService(
            [
                _spec(),
                _spec().model_copy(update={"city_key": "London", "display_name": "London, England, United Kingdom"}),
            ]
        ),
        temperature_provider=_FakeTemperatureProvider(_reference()),
        signal_service=TemperatureSignalService(),
        order_manager=order_manager,
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 2, 0, tzinfo=timezone.utc),
    )

    service.run_cycle(mode="live_execute")

    assert order_manager.snapshot_order_ids == ["order-1", "order-2"]
    assert portfolio_service.calls == 2


def test_temperature_signal_service_uses_hourly_high_to_daily_high_interval() -> None:
    signal = TemperatureSignalService().generate(
        reference=_interval_reference(),
        shares_per_bucket=Decimal("100"),
        unit="C",
    )

    assert signal.target_bucket_values == [16, 17]


def test_temperature_signal_service_weights_market_probabilities_and_returns_two_targets() -> None:
    signal = TemperatureSignalService().generate(
        reference=_weighted_reference(),
        shares_per_bucket=Decimal("100"),
        unit="C",
        market_spec=_weighted_spec(),
    )

    assert signal.target_bucket_values == [12, 13]


def test_temperature_signal_service_expands_single_point_weather_signal_to_two_market_weighted_targets() -> None:
    signal = TemperatureSignalService().generate(
        reference=_point_reference(),
        shares_per_bucket=Decimal("100"),
        unit="C",
        market_spec=_point_weighted_spec(),
    )

    assert signal.target_bucket_values == [16, 15]


def test_weather_service_skips_day_when_daemon_starts_after_local_order_time(tmp_path, monkeypatch) -> None:
    service, temperature_provider, order_manager = _service(
        tmp_path,
        city=_resolved_city("America/New_York"),
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 7, 1, tzinfo=timezone.utc),
    )

    report = service.run_cycle(mode="live_execute")

    assert report.cities[0].schedule_status == "missed_order_window"
    assert "missed_order_window" in report.cities[0].warnings
    assert temperature_provider.calls == 0
    assert order_manager.calls == 0


def test_weather_service_fetches_reference_at_window_and_waits_for_next_order_check(tmp_path, monkeypatch) -> None:
    service, temperature_provider, order_manager = _service(
        tmp_path,
        city=_resolved_city("UTC"),
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 2, 0, tzinfo=timezone.utc),
    )

    first = service.run_cycle(mode="live_execute")

    assert first.cities[0].schedule_status == "order_check_due"
    assert first.cities[0].local_today == datetime(2026, 3, 24, tzinfo=timezone.utc).date()
    assert first.cities[0].market_date == datetime(2026, 3, 24, tzinfo=timezone.utc).date()
    assert first.cities[0].same_local_day is True
    assert first.cities[0].reference_high_f == Decimal("52")
    assert first.cities[0].reference_high_c == Decimal("11.111")
    assert temperature_provider.calls == 1
    assert temperature_provider.source_urls == ["https://www.wunderground.com/history/daily/us/ca/KSFO"]
    assert order_manager.calls == 1

    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 2, 5, tzinfo=timezone.utc),
    )
    second = service.run_cycle(mode="live_execute")

    assert second.cities[0].schedule_status == "waiting_for_order_check"
    assert temperature_provider.calls == 1
    assert order_manager.calls == 1


def test_weather_service_uses_market_unit_for_target_values(tmp_path, monkeypatch) -> None:
    fahrenheit_reference = TemperatureReference(
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        source_url="https://www.wunderground.com/weather/37.77493,-122.41942",
        source_unit="F",
        high_f=Decimal("53"),
        high_c=Decimal("11.667"),
        fetched_at=datetime(2026, 3, 24, 2, tzinfo=timezone.utc),
    )
    service, _, order_manager = _service(
        tmp_path,
        city=_resolved_city("UTC"),
        spec=_fahrenheit_spec(),
        reference=fahrenheit_reference,
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 2, 0, tzinfo=timezone.utc),
    )

    report = service.run_cycle(mode="dry_run")

    assert report.cities[0].target_bucket_values == [53]
    assert report.cities[0].matched_bucket_values == [53]
    assert order_manager.calls == 1


def test_weather_service_reports_hourly_and_daily_reference_interval(tmp_path, monkeypatch) -> None:
    service, _, order_manager = _service(
        tmp_path,
        city=_resolved_city("UTC"),
        spec=_interval_spec(),
        reference=_interval_reference(),
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 26, 2, 0, tzinfo=timezone.utc),
    )

    report = service.run_cycle(mode="dry_run")

    assert report.cities[0].reference_high_f == Decimal("62")
    assert report.cities[0].hourly_high_f == Decimal("61")
    assert report.cities[0].reference_interval_low_f == Decimal("61")
    assert report.cities[0].reference_interval_high_f == Decimal("62")
    assert report.cities[0].reference_interval_low_c == Decimal("16.111")
    assert report.cities[0].reference_interval_high_c == Decimal("16.667")
    assert report.cities[0].target_bucket_values == [16, 17]
    assert order_manager.calls == 1


def test_weather_service_uses_market_weighted_two_bucket_signal(tmp_path, monkeypatch) -> None:
    service, _, order_manager = _service(
        tmp_path,
        city=_resolved_city("UTC"),
        spec=_weighted_spec(),
        reference=_weighted_reference(),
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 27, 2, 0, tzinfo=timezone.utc),
    )

    report = service.run_cycle(mode="dry_run")

    assert report.cities[0].target_bucket_values == [12, 13]
    assert order_manager.calls == 1


def test_weather_service_uses_market_weighted_two_bucket_signal_for_single_point_reference(tmp_path, monkeypatch) -> None:
    service, _, order_manager = _service(
        tmp_path,
        city=_resolved_city("UTC"),
        spec=_point_weighted_spec(),
        reference=_point_reference(),
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 27, 2, 0, tzinfo=timezone.utc),
    )

    report = service.run_cycle(mode="dry_run")

    assert report.cities[0].target_bucket_values == [16, 15]
    assert order_manager.calls == 1


def test_weather_service_dry_run_ignores_local_order_time_and_check_interval(tmp_path, monkeypatch) -> None:
    service, temperature_provider, order_manager = _service(
        tmp_path,
        city=_resolved_city("America/New_York"),
    )
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 7, 1, tzinfo=timezone.utc),
    )

    first = service.run_cycle(mode="dry_run")
    second = service.run_cycle(mode="dry_run")

    assert first.cities[0].schedule_status == "order_check_due"
    assert second.cities[0].schedule_status == "order_check_due"
    assert temperature_provider.calls == 1
    assert order_manager.calls == 2


def test_weather_service_refreshes_cached_reference_when_market_source_url_changes(tmp_path, monkeypatch) -> None:
    city = _resolved_city("UTC")
    service, temperature_provider, _ = _service(tmp_path, city=city)
    store = FileCityScheduleStore(tmp_path / "schedule.json")
    ledger = store.load()
    store.set_day(
        ledger,
        CityScheduleDayState(
            city_key=city.city_key,
            local_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
            timezone=city.timezone,
            reference=TemperatureReference(
                target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
                source_url=city.wunderground_url,
                source_unit="F",
                high_f=Decimal("68"),
                high_c=Decimal("20.000"),
                fetched_at=datetime(2026, 3, 24, 1, tzinfo=timezone.utc),
            ),
            target_bucket_values=[20],
            shares_per_bucket=Decimal("10"),
        ),
    )
    store.save(ledger)
    monkeypatch.setattr(
        "pm_path_arb.weather.service.utc_now",
        lambda: datetime(2026, 3, 24, 2, 0, tzinfo=timezone.utc),
    )

    report = service.run_cycle(mode="dry_run")

    assert temperature_provider.calls == 1
    assert temperature_provider.source_urls == ["https://www.wunderground.com/history/daily/us/ca/KSFO"]
    assert report.cities[0].reference_high_f == Decimal("52")
