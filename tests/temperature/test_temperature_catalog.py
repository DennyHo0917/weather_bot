from datetime import date
from decimal import Decimal

from pm_path_arb.temperature.catalog import (
    CatalogCityContext,
    MarketRejectionReason,
    TemperatureBucketLabelParser,
    TemperatureMarketCatalogService,
    TemperatureMarketEligibilityService,
)
from pm_path_arb.temperature.catalog.discovery import _supplemental_global_temperature_city_queries
from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.types import TemperatureBucketShape, TemperatureMarketState, TemperatureMetric


def test_temperature_bucket_label_parser_supports_celsius_and_fahrenheit() -> None:
    parser = TemperatureBucketLabelParser()

    exact = parser.parse("30C")
    bounded = parser.parse("68F to 70F")
    open_high = parser.parse("28C or higher")
    open_low = parser.parse("below 10C")

    assert exact.bucket_shape is TemperatureBucketShape.EXACT
    assert exact.lower_bound_c == Decimal("30")
    assert bounded.bucket_shape is TemperatureBucketShape.BOUNDED
    assert bounded.lower_bound_c == Decimal("20")
    assert bounded.upper_bound_c == Decimal("21")
    assert open_high.bucket_shape is TemperatureBucketShape.OPEN_HIGH
    assert open_low.bucket_shape is TemperatureBucketShape.OPEN_LOW


def test_temperature_bucket_label_parser_supports_full_market_questions() -> None:
    parser = TemperatureBucketLabelParser()

    exact = parser.parse("Will the highest temperature in London be 12°C on April 2?")
    open_low = parser.parse("Will the highest temperature in London be 8°C or below on April 2?")
    open_high = parser.parse("Will the highest temperature in London be 18°C or higher on April 2?")
    bounded_f = parser.parse("Will the highest temperature in Los Angeles be between 72-73°F on April 3?")

    assert exact.bucket_shape is TemperatureBucketShape.EXACT
    assert exact.lower_bound_c == Decimal("12")
    assert open_low.bucket_shape is TemperatureBucketShape.OPEN_LOW
    assert open_low.upper_bound_c == Decimal("8")
    assert open_high.bucket_shape is TemperatureBucketShape.OPEN_HIGH
    assert open_high.lower_bound_c == Decimal("18")
    assert bounded_f.bucket_shape is TemperatureBucketShape.BOUNDED
    assert bounded_f.reference_unit == "F"
    assert bounded_f.lower_bound_ref == Decimal("72")
    assert bounded_f.upper_bound_ref == Decimal("73")
    assert bounded_f.lower_bound_c == Decimal("22")
    assert bounded_f.upper_bound_c == Decimal("22")


def test_temperature_market_eligibility_requires_multiple_visible_buckets() -> None:
    event = TemperatureMarketEvent(
        market_event_id="market-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="evt-1",
        metric=TemperatureMetric.DAILY_HIGH,
        state=TemperatureMarketState.NORMALIZED,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="token-1",
                condition_id="condition-1",
                raw_label="20C",
                bucket_label="20C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("20"),
                upper_bound_c=Decimal("20"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )

    decision = TemperatureMarketEligibilityService().evaluate(event)

    assert decision.eligible is False
    assert decision.reason is MarketRejectionReason.TOO_FEW_BUCKETS


def test_temperature_market_catalog_service_normalizes_gamma_event_payload() -> None:
    service = TemperatureMarketCatalogService()
    city = CatalogCityContext(
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        search_terms=("Shanghai",),
    )
    snapshot = service.discover_from_event_payloads(
        city,
        [
            {
                "id": "event-1",
                "slug": "shanghai-high-apr-1",
                "title": "Highest temperature in Shanghai on April 1, 2026",
                "resolutionSource": "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
                "endDate": "2026-04-01T12:00:00Z",
                "markets": [
                    {
                        "id": "market-1",
                        "conditionId": "condition-1",
                        "question": "20C to 21C",
                        "clobTokenIds": '["yes-token-1","no-token-1"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.21",
                        "bestAsk": "0.23",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-2",
                        "conditionId": "condition-2",
                        "question": "22C or higher",
                        "clobTokenIds": '["yes-token-2","no-token-2"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.18",
                        "bestAsk": "0.20",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            }
        ],
    )

    assert len(snapshot.eligible_events) == 1
    event = snapshot.eligible_events[0]
    assert event.city_key == "shanghai"
    assert event.state is TemperatureMarketState.ELIGIBLE
    assert event.metric is TemperatureMetric.DAILY_HIGH
    assert event.resolution_source.url == "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD"
    assert event.resolution_source.source_name == "wunderground.com"
    assert event.resolution_source.metric is TemperatureMetric.DAILY_HIGH
    assert event.resolution_source.metadata["parse_status"] == "parsed"
    assert [bucket.token_id for bucket in event.buckets] == ["yes-token-1", "yes-token-2"]
    assert event.buckets[0].no_token_id == "no-token-1"
    assert event.buckets[0].no_best_bid is None
    assert event.buckets[0].no_best_ask is None
    assert snapshot.rejected_events == []


def test_temperature_market_catalog_service_rejects_unparseable_resolution_source() -> None:
    service = TemperatureMarketCatalogService()
    city = CatalogCityContext(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
    )
    snapshot = service.discover_from_event_payloads(
        city,
        [
            {
                "id": "event-2",
                "slug": "london-high-apr-1",
                "title": "Highest temperature in London on April 1, 2026",
                "resolutionSource": "TBD official source",
                "endDate": "2026-04-01T18:00:00Z",
                "markets": [
                    {
                        "id": "market-1",
                        "conditionId": "condition-1",
                        "question": "21C",
                        "clobTokenIds": '["yes-token-1","no-token-1"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.20",
                        "bestAsk": "0.24",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-2",
                        "conditionId": "condition-2",
                        "question": "22C",
                        "clobTokenIds": '["yes-token-2","no-token-2"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.19",
                        "bestAsk": "0.25",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            }
        ],
    )

    assert snapshot.eligible_events == []
    assert len(snapshot.rejected_events) == 1
    assert snapshot.rejected_events[0].reason is MarketRejectionReason.UNPARSEABLE_RESOLUTION_SOURCE


def test_temperature_market_catalog_service_rejects_non_wunderground_resolution_source() -> None:
    service = TemperatureMarketCatalogService()
    city = CatalogCityContext(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
    )
    snapshot = service.discover_from_event_payloads(
        city,
        [
            {
                "id": "event-non-wu",
                "slug": "london-high-apr-1-non-wu",
                "title": "Highest temperature in London on April 1, 2026",
                "resolutionSource": "https://www.weather.gov/wrh/timeseries?site=EGLL",
                "endDate": "2026-04-01T18:00:00Z",
                "markets": [
                    {
                        "id": "market-1",
                        "conditionId": "condition-1",
                        "question": "21C",
                        "clobTokenIds": '["yes-token-1","no-token-1"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.20",
                        "bestAsk": "0.24",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-2",
                        "conditionId": "condition-2",
                        "question": "22C",
                        "clobTokenIds": '["yes-token-2","no-token-2"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.19",
                        "bestAsk": "0.25",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            }
        ],
    )

    assert snapshot.eligible_events == []
    assert len(snapshot.rejected_events) == 1
    assert snapshot.rejected_events[0].reason is MarketRejectionReason.UNSUPPORTED_RESOLUTION_SOURCE


def test_temperature_market_catalog_service_rejects_low_temperature_events() -> None:
    service = TemperatureMarketCatalogService()
    city = CatalogCityContext(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
    )
    snapshot = service.discover_from_event_payloads(
        city,
        [
            {
                "id": "event-low",
                "slug": "lowest-temperature-in-london-on-april-15-2026",
                "title": "Lowest temperature in London on April 15, 2026",
                "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLL",
                "endDate": "2026-04-15T18:00:00Z",
                "markets": [
                    {
                        "id": "market-1",
                        "conditionId": "condition-1",
                        "question": "11C",
                        "clobTokenIds": '["yes-token-1","no-token-1"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.20",
                        "bestAsk": "0.24",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-2",
                        "conditionId": "condition-2",
                        "question": "12C",
                        "clobTokenIds": '["yes-token-2","no-token-2"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.19",
                        "bestAsk": "0.25",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            }
        ],
    )

    assert snapshot.eligible_events == []
    assert len(snapshot.rejected_events) == 1
    assert snapshot.rejected_events[0].reason is MarketRejectionReason.WRONG_METRIC
    assert "daily_high metric" in snapshot.rejected_events[0].details


def test_temperature_market_catalog_service_infers_city_name_from_low_temperature_slug() -> None:
    service = TemperatureMarketCatalogService()

    city_name = service.infer_city_name(
        {
            "slug": "lowest-temperature-in-tel-aviv-on-april-15-2026",
        }
    )

    assert city_name == "tel aviv"


class _GlobalSearchSourceWithLowTemperatureEvent:
    def public_search(self, **kwargs):
        return {
            "events": [
                {
                    "id": "event-low",
                    "slug": "lowest-temperature-in-oslo-on-april-2-2026",
                    "title": "Lowest temperature in Oslo on April 2, 2026",
                }
            ]
        }

    def list_events(self, *, active_only: bool = True, limit: int = 100, offset: int = 0):
        assert active_only is True
        assert limit == 200
        assert offset == 0
        return []


def test_temperature_market_catalog_service_scans_low_temperature_events_for_metric_classification() -> None:
    service = TemperatureMarketCatalogService(search_source=_GlobalSearchSourceWithLowTemperatureEvent())

    payloads = service.scan_active_event_payloads()

    assert {payload["id"] for payload in payloads} == {"event-low"}


class _SearchSourceWithEventDetail:
    def public_search(self, **kwargs):
        assert kwargs["query"] == "London"
        return {
            "events": [
                {
                    "id": "event-3",
                    "slug": "london-high-apr-2",
                    "title": "Highest temperature in London on April 2, 2026",
                }
            ]
        }

    def get_event(self, event_id: str):
        assert event_id == "event-3"
        return {
            "id": "event-3",
            "slug": "london-high-apr-2",
            "title": "Highest temperature in London on April 2, 2026",
            "description": (
                "Resolves according to the Heathrow weather station "
                "https://www.wunderground.com/history/daily/gb/london/EGLL"
            ),
            "endDate": "2026-04-02T18:00:00Z",
            "markets": [
                {
                    "id": "market-1",
                    "conditionId": "condition-1",
                    "question": "18C",
                    "clobTokenIds": '["yes-token-1","no-token-1"]',
                    "outcomes": '["Yes","No"]',
                    "bestBid": "0.20",
                    "bestAsk": "0.24",
                    "tickSize": "0.01",
                    "minOrderSize": "1",
                    "active": True,
                },
                {
                    "id": "market-2",
                    "conditionId": "condition-2",
                    "question": "19C",
                    "clobTokenIds": '["yes-token-2","no-token-2"]',
                    "outcomes": '["Yes","No"]',
                    "bestBid": "0.21",
                    "bestAsk": "0.25",
                    "tickSize": "0.01",
                    "minOrderSize": "1",
                    "active": True,
                },
            ],
        }


class _GlobalSearchSourceWithSupplementalListEvents:
    def public_search(self, **kwargs):
        return {
            "events": [
                {
                    "id": "event-1",
                    "slug": "london-high-apr-2",
                    "title": "Highest temperature in London on April 2, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLL",
                    "endDate": "2026-04-02T18:00:00Z",
                    "markets": [
                        {
                            "id": "market-1",
                            "conditionId": "condition-1",
                            "question": "18C",
                            "clobTokenIds": '["yes-token-1","no-token-1"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.20",
                            "bestAsk": "0.24",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                        {
                            "id": "market-2",
                            "conditionId": "condition-2",
                            "question": "19C",
                            "clobTokenIds": '["yes-token-2","no-token-2"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.21",
                            "bestAsk": "0.25",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                }
            ]
        }

    def list_events(self, *, active_only: bool = True, limit: int = 100, offset: int = 0):
        assert active_only is True
        assert limit == 200
        assert offset == 0
        return [
            {
                "id": "event-1",
                "slug": "london-high-apr-2",
                "title": "Highest temperature in London on April 2, 2026",
                "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLL",
                "endDate": "2026-04-02T18:00:00Z",
                "markets": [
                    {
                        "id": "market-1",
                        "conditionId": "condition-1",
                        "question": "18C",
                        "clobTokenIds": '["yes-token-1","no-token-1"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.20",
                        "bestAsk": "0.24",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-2",
                        "conditionId": "condition-2",
                        "question": "19C",
                        "clobTokenIds": '["yes-token-2","no-token-2"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.21",
                        "bestAsk": "0.25",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            },
            {
                "id": "event-2",
                "slug": "amsterdam-high-apr-2",
                "title": "Highest temperature in Amsterdam on April 2, 2026",
                "resolutionSource": "https://www.wunderground.com/history/daily/nl/amsterdam/EHAM",
                "endDate": "2026-04-02T18:00:00Z",
                "markets": [
                    {
                        "id": "market-3",
                        "conditionId": "condition-3",
                        "question": "11C",
                        "clobTokenIds": '["yes-token-3","no-token-3"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.22",
                        "bestAsk": "0.26",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-4",
                        "conditionId": "condition-4",
                        "question": "12C",
                        "clobTokenIds": '["yes-token-4","no-token-4"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.23",
                        "bestAsk": "0.27",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            },
        ]


class _GlobalSearchSourceWithCitySupplementOnly:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def public_search(self, **kwargs):
        query = kwargs["query"]
        self.queries.append(query)
        if query != "Austin":
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-austin",
                    "slug": "highest-temperature-in-austin-on-april-2-2026",
                    "title": "Highest temperature in Austin on April 2, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/us/tx/austin/KAUS",
                    "endDate": "2026-04-02T18:00:00Z",
                    "markets": [
                        {
                            "id": "market-austin-1",
                            "conditionId": "condition-austin-1",
                            "question": "28C",
                            "clobTokenIds": '["yes-token-austin-1","no-token-austin-1"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.20",
                            "bestAsk": "0.24",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        }
                    ],
                }
            ]
        }

    def list_events(self, *, active_only: bool = True, limit: int = 100, offset: int = 0):
        assert active_only is True
        assert limit == 200
        assert offset == 0
        return []


def test_temperature_market_catalog_service_enriches_search_results_with_event_detail() -> None:
    service = TemperatureMarketCatalogService(search_source=_SearchSourceWithEventDetail())
    city = CatalogCityContext(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
    )

    snapshot = service.discover_city_events(city)

    assert len(snapshot.eligible_events) == 1
    event = snapshot.eligible_events[0]
    assert event.resolution_source.station_name == "Heathrow"


def test_temperature_market_catalog_service_merges_public_search_and_list_events() -> None:
    service = TemperatureMarketCatalogService(search_source=_GlobalSearchSourceWithSupplementalListEvents())

    payloads = service.scan_active_event_payloads()

    assert {payload["id"] for payload in payloads} == {"event-1", "event-2"}


def test_temperature_market_catalog_service_supplements_global_search_with_supported_city_queries() -> None:
    search_source = _GlobalSearchSourceWithCitySupplementOnly()
    service = TemperatureMarketCatalogService(search_source=search_source)

    payloads = service.scan_active_event_payloads()

    assert {payload["id"] for payload in payloads} == {"event-austin"}
    assert "Austin" in search_source.queries


def test_supplemental_global_temperature_city_queries_include_new_cities() -> None:
    queries = set(_supplemental_global_temperature_city_queries())

    assert {"Cape Town", "Lagos", "Jeddah"} <= queries
