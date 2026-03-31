from datetime import datetime, timezone
from decimal import Decimal

import httpx

from pm_path_arb.config.models import TradingConfig
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot
from pm_path_arb.weather.models import ResolvedCity, TemperatureBucket, WeatherMarketSpec, WeatherSignal
from pm_path_arb.weather.orders import PassiveBuyOrderManager


class _FakeTradingClient:
    def __init__(self) -> None:
        self.created = []
        self.cancelled = []

    def create_and_submit_order(self, order_args, *, options=None, order_type="GTC"):
        self.created.append((order_args, options, order_type))
        return {"orderID": "order-1"}

    def cancel_order(self, order_id: str):
        self.cancelled.append(order_id)
        return {"canceled": [order_id]}


class _FakePublicClient:
    def get_orderbook(self, token_id: str):
        return {
            "market": "0xcond",
            "asset_id": token_id,
            "timestamp": "2026-03-24T00:00:00Z",
            "min_order_size": "1",
            "tick_size": "0.01",
            "bids": [{"price": "0.20", "size": "100"}],
            "asks": [{"price": "0.24", "size": "100"}],
        }


class _UnavailablePublicClient:
    def get_orderbook(self, token_id: str):
        request = httpx.Request("GET", f"https://clob.polymarket.com/book?token_id={token_id}")
        response = httpx.Response(status_code=404, request=request)
        raise httpx.HTTPStatusError("not found", request=request, response=response)


class _NoPassivePricePublicClient:
    def get_orderbook(self, token_id: str):
        return {
            "market": "0xcond",
            "asset_id": token_id,
            "timestamp": "2026-03-24T00:00:00Z",
            "min_order_size": "1",
            "tick_size": "0.01",
            "bids": [{"price": "0.35", "size": "100"}],
            "asks": [{"price": "0.35", "size": "100"}],
        }


class _PairCapPublicClient:
    def __init__(self) -> None:
        self._books = {
            "tok-17-yes": {
                "market": "0xcond-17",
                "asset_id": "tok-17-yes",
                "timestamp": "2026-03-24T00:00:00Z",
                "min_order_size": "1",
                "tick_size": "0.01",
                "bids": [{"price": "0.45", "size": "100"}],
                "asks": [{"price": "0.47", "size": "100"}],
            },
            "tok-18-yes": {
                "market": "0xcond-18",
                "asset_id": "tok-18-yes",
                "timestamp": "2026-03-24T00:00:00Z",
                "min_order_size": "1",
                "tick_size": "0.01",
                "bids": [{"price": "0.41", "size": "100"}],
                "asks": [{"price": "0.43", "size": "100"}],
            },
        }

    def get_orderbook(self, token_id: str):
        return self._books[token_id]


class _LowPricePairPublicClient:
    def __init__(self) -> None:
        self._books = {
            "tok-13-yes": {
                "market": "0xcond-13",
                "asset_id": "tok-13-yes",
                "timestamp": "2026-03-24T00:00:00Z",
                "min_order_size": "1",
                "tick_size": "0.01",
                "bids": [{"price": "0.20", "size": "100"}],
                "asks": [{"price": "0.22", "size": "100"}],
            },
            "tok-14-yes": {
                "market": "0xcond-14",
                "asset_id": "tok-14-yes",
                "timestamp": "2026-03-24T00:00:00Z",
                "min_order_size": "1",
                "tick_size": "0.01",
                "bids": [{"price": "0.20", "size": "100"}],
                "asks": [{"price": "0.22", "size": "100"}],
            },
        }

    def get_orderbook(self, token_id: str):
        return self._books[token_id]


def _snapshot(open_orders=None) -> LivePortfolioSnapshot:
    return LivePortfolioSnapshot(
        funder_address="0x2222222222222222222222222222222222222222",
        api_credentials_loaded=True,
        total_value_usd=None,
        current_positions=[],
        closed_positions=[],
        recent_activity=[],
        open_orders=open_orders or [],
        generated_at=datetime(2026, 3, 24, tzinfo=timezone.utc),
    )


def _city() -> ResolvedCity:
    return ResolvedCity(
        city_key="San Francisco",
        requested_name="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        latitude=37.77493,
        longitude=-122.41942,
        country_code="US",
        country="United States",
        admin1="California",
        reference_unit="F",
        wunderground_url="https://www.wunderground.com/weather/37.77493,-122.41942",
        market_terms=("san francisco",),
    )


def _spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        event_id="event-sf",
        event_slug="sf-temp-2026-03-24",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond",
                token_id="tok-13-yes",
                question="Will the high temperature in San Francisco be 13C?",
                bucket_values=(13,),
            )
        ],
    )


def _paired_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        event_id="event-sf-pair",
        event_slug="sf-temp-pair-2026-03-24",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-17",
                token_id="tok-17-yes",
                question="Will the high temperature in San Francisco be 17C?",
                bucket_values=(17,),
            ),
            TemperatureBucket(
                condition_id="0xcond-18",
                token_id="tok-18-yes",
                question="Will the high temperature in San Francisco be 18C?",
                bucket_values=(18,),
            ),
        ],
    )


def _low_price_paired_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="San Francisco",
        display_name="San Francisco, California, United States",
        timezone="UTC",
        target_date=datetime(2026, 3, 24, tzinfo=timezone.utc).date(),
        event_id="event-sf-low-pair",
        event_slug="sf-temp-low-pair-2026-03-24",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-13",
                token_id="tok-13-yes",
                question="Will the high temperature in San Francisco be 13C?",
                bucket_values=(13,),
            ),
            TemperatureBucket(
                condition_id="0xcond-14",
                token_id="tok-14-yes",
                question="Will the high temperature in San Francisco be 14C?",
                bucket_values=(14,),
            ),
        ],
    )


def _open_ended_spec() -> WeatherMarketSpec:
    return WeatherMarketSpec(
        city_key="Hong Kong",
        display_name="Hong Kong",
        timezone="Asia/Hong_Kong",
        target_date=datetime(2026, 3, 25, tzinfo=timezone.utc).date(),
        event_id="event-hk",
        event_slug="hk-temp-2026-03-25",
        unit="C",
        buckets=[
            TemperatureBucket(
                condition_id="0xcond-hk-28plus",
                token_id="tok-hk-28plus-yes",
                question="Will the highest temperature in Hong Kong be 28°C or higher on March 25?",
                bucket_values=(28,),
                lower_bound_c=Decimal("28"),
                upper_bound_c=None,
            )
        ],
    )


def _trading_config() -> TradingConfig:
    return TradingConfig(
        target_cities=["San Francisco"],
        shares_per_bucket="10",
        order_check_interval_minutes=10,
        redeem_check_interval_minutes=30,
        order_type="GTC",
        max_reprices_per_run=3,
        reprice_drift_ticks=3,
        tick_improvement=1,
    )


def test_order_manager_creates_passive_buy_order_inside_spread() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_FakePublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_spec(),
        signal=WeatherSignal(target_bucket_values=[13], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("13.2")),
        snapshot=_snapshot(),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="live_execute",
    )

    assert actions[0].action == "create_order"
    assert actions[0].price == Decimal("0.21")
    assert actions[0].best_bid == Decimal("0.20")
    assert actions[0].best_ask == Decimal("0.24")
    assert actions[0].tick_size == Decimal("0.01")
    assert actions[0].computed_target_price == Decimal("0.21")
    assert trading.created[0][0]["price"] == "0.21"


def test_order_manager_reprices_when_drift_exceeds_threshold() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_FakePublicClient(),
    )
    open_orders = [{"id": "order-1", "asset_id": "tok-13-yes", "price": "0.15", "size": "10"}]

    actions = manager.execute(
        city=_city(),
        spec=_spec(),
        signal=WeatherSignal(target_bucket_values=[13], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("13.2")),
        snapshot=_snapshot(open_orders=open_orders),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="live_execute",
    )

    assert [action.action for action in actions] == ["cancel_order", "reprice_order"]
    assert trading.cancelled == ["order-1"]
    assert trading.created[0][0]["price"] == "0.18"


def test_order_manager_dedupes_targets_that_land_in_same_open_ended_bucket() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_FakePublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_open_ended_spec(),
        signal=WeatherSignal(target_bucket_values=[31, 32], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("31.111")),
        snapshot=_snapshot(),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="dry_run",
    )

    assert [action.action for action in actions] == ["would_create_order"]
    assert actions[0].target_bucket_value == 31
    assert actions[0].token_id == "tok-hk-28plus-yes"


def test_order_manager_skips_when_orderbook_is_unavailable() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_UnavailablePublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_spec(),
        signal=WeatherSignal(target_bucket_values=[13], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("13.2")),
        snapshot=_snapshot(),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="live_execute",
    )

    assert [action.action for action in actions] == ["skip_orderbook_unavailable"]
    assert "HTTPStatusError" in (actions[0].reason or "")


def test_order_manager_dry_run_falls_back_to_pair_cost_cap_when_no_passive_price() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_NoPassivePricePublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_spec(),
        signal=WeatherSignal(target_bucket_values=[13], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("13.2")),
        snapshot=_snapshot(),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="dry_run",
    )

    assert [action.action for action in actions] == ["would_create_order"]
    assert actions[0].price == Decimal("0.80")
    assert actions[0].reason == "dry_run_fallback_no_passive_price"
    assert actions[0].best_bid == Decimal("0.35")
    assert actions[0].best_ask == Decimal("0.35")
    assert actions[0].tick_size == Decimal("0.01")
    assert actions[0].computed_target_price is None


def test_order_manager_skips_market_when_adjacent_bucket_total_price_exceeds_profit_floor() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_PairCapPublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_paired_spec(),
        signal=WeatherSignal(target_bucket_values=[17, 18], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("17.55")),
        snapshot=_snapshot(),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="live_execute",
    )

    assert [action.action for action in actions] == ["skip_market_combo_price", "skip_market_combo_price"]
    assert sum(action.price for action in actions if action.price is not None) > Decimal("0.80")
    assert [action.price for action in actions] == [Decimal("0.46"), Decimal("0.42")]
    assert [action.best_bid for action in actions] == [Decimal("0.45"), Decimal("0.41")]
    assert [action.best_ask for action in actions] == [Decimal("0.47"), Decimal("0.43")]
    assert [action.computed_target_price for action in actions] == [Decimal("0.46"), Decimal("0.42")]
    assert [action.paired_combo_total_price for action in actions] == [Decimal("0.88"), Decimal("0.88")]
    assert [action.paired_entry_cost_cap for action in actions] == [Decimal("0.80"), Decimal("0.80")]
    assert trading.created == []


def test_order_manager_reserves_available_balance_across_bucket_creates() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_LowPricePairPublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_low_price_paired_spec(),
        signal=WeatherSignal(target_bucket_values=[13, 14], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("13.55")),
        snapshot=_snapshot(),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="live_execute",
        available_balance_usd=Decimal("3"),
    )

    assert [action.action for action in actions] == ["create_order", "skip_insufficient_available_balance"]
    assert trading.created[0][0]["token_id"] == "tok-13-yes"
    assert trading.created[0][0]["price"] == "0.21"


def test_order_manager_pre_reserves_existing_open_order_notional() -> None:
    trading = _FakeTradingClient()
    manager = PassiveBuyOrderManager(
        trading_client=trading,
        public_client=_LowPricePairPublicClient(),
    )

    actions = manager.execute(
        city=_city(),
        spec=_low_price_paired_spec(),
        signal=WeatherSignal(target_bucket_values=[13, 14], shares_per_bucket=Decimal("10"), reference_high_c=Decimal("13.55")),
        snapshot=_snapshot(
            open_orders=[
                {"id": "existing-order", "asset_id": "tok-other-yes", "price": "0.15", "size": "10"},
            ]
        ),
        trading_config=_trading_config(),
        order_check_due=True,
        mode="live_execute",
        available_balance_usd=Decimal("4.2"),
    )

    assert [action.action for action in actions] == ["create_order", "skip_insufficient_available_balance"]
    assert trading.created[0][0]["token_id"] == "tok-13-yes"
