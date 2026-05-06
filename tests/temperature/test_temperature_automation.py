from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.temperature.catalog import TemperatureMarketCatalogService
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
from pm_path_arb.temperature.forecast import ForecastProviderRegistry, TemperatureForecastPipelineService
from pm_path_arb.temperature.models import ProviderForecast
from pm_path_arb.temperature.orchestration import (
    TemperatureForecastCycleBuilder,
    TemperaturePaperAutomationService,
    TemperaturePaperSessionService,
)
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureRuntimeMode,
)
from pm_path_arb.weather.models import CityResolutionResult, ResolvedCity


class _FakeCityResolutionService:
    def resolve_many(self, requested_names: list[str]) -> list[CityResolutionResult]:
        assert requested_names == ["london"]
        return [
            CityResolutionResult(
                requested_name="london",
                status="resolved",
                city=ResolvedCity(
                    city_key="london",
                    requested_name="london",
                    display_name="London",
                    timezone="Europe/London",
                    latitude=51.5072,
                    longitude=-0.1276,
                    country_code="GB",
                    country="United Kingdom",
                    admin1="England",
                    reference_unit="C",
                    wunderground_url="https://example.com/london",
                    market_terms=("london",),
                ),
            )
        ]


class _FakeSearchSource:
    def public_search(self, **kwargs):
        assert kwargs["query"] == "London"
        return {
            "events": [
                {
                    "id": "event-1",
                    "slug": "london-high-apr-1",
                    "title": "Highest temperature in London on April 1, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLL",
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
                            "question": "22C or higher",
                            "clobTokenIds": '["yes-token-2","no-token-2"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.15",
                            "bestAsk": "0.19",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                }
            ]
        }


class _FakeGlobalSearchSource:
    def public_search(self, **kwargs):
        assert kwargs["events_status"] == "active"
        query = kwargs["query"]
        if query not in {"highest temperature", "temperature in", "temperature", "weather"}:
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-1",
                    "slug": "london-high-apr-1",
                    "title": "Highest temperature in London on April 1, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLC",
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
                            "question": "22C or higher",
                            "clobTokenIds": '["yes-token-2","no-token-2"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.15",
                            "bestAsk": "0.19",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                },
                {
                    "id": "event-2",
                    "slug": "shanghai-high-apr-1",
                    "title": "Highest temperature in Shanghai on April 1, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
                    "endDate": "2026-04-01T12:00:00Z",
                    "markets": [
                        {
                            "id": "market-3",
                            "conditionId": "condition-3",
                            "question": "18C",
                            "clobTokenIds": '["yes-token-3","no-token-3"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.25",
                            "bestAsk": "0.29",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                        {
                            "id": "market-4",
                            "conditionId": "condition-4",
                            "question": "19C or higher",
                            "clobTokenIds": '["yes-token-4","no-token-4"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.18",
                            "bestAsk": "0.22",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                },
            ]
        }

    def list_events(self, *, active_only: bool = True, limit: int = 100, offset: int = 0):
        assert active_only is True
        assert limit == 200
        assert offset == 0
        return []


class _FakeGlobalSearchSourceWithSupplementalListEvent(_FakeGlobalSearchSource):
    def public_search(self, **kwargs):
        assert kwargs["events_status"] == "active"
        query = kwargs["query"]
        if query not in {"highest temperature", "temperature in", "temperature", "weather"}:
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-1",
                    "slug": "london-high-apr-1",
                    "title": "Highest temperature in London on April 1, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLC",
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
                            "question": "22C or higher",
                            "clobTokenIds": '["yes-token-2","no-token-2"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.15",
                            "bestAsk": "0.19",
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
                "id": "event-2",
                "slug": "shanghai-high-apr-1",
                "title": "Highest temperature in Shanghai on April 1, 2026",
                "resolutionSource": "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
                "endDate": "2026-04-01T12:00:00Z",
                "markets": [
                    {
                        "id": "market-3",
                        "conditionId": "condition-3",
                        "question": "18C",
                        "clobTokenIds": '["yes-token-3","no-token-3"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.25",
                        "bestAsk": "0.29",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                    {
                        "id": "market-4",
                        "conditionId": "condition-4",
                        "question": "19C or higher",
                        "clobTokenIds": '["yes-token-4","no-token-4"]',
                        "outcomes": '["Yes","No"]',
                        "bestBid": "0.18",
                        "bestAsk": "0.22",
                        "tickSize": "0.01",
                        "minOrderSize": "1",
                        "active": True,
                    },
                ],
            }
        ]


class _FakeGlobalCityResolutionService:
    def resolve_many(self, requested_names: list[str]) -> list[CityResolutionResult]:
        assert set(requested_names) == {"London", "Shanghai"}
        return [
            CityResolutionResult(
                requested_name="London",
                status="resolved",
                city=ResolvedCity(
                    city_key="london",
                    requested_name="London",
                    display_name="London",
                    timezone="Europe/London",
                    latitude=51.5072,
                    longitude=-0.1276,
                    country_code="GB",
                    country="United Kingdom",
                    admin1="England",
                    reference_unit="C",
                    wunderground_url="https://example.com/london",
                    market_terms=("london",),
                ),
            ),
            CityResolutionResult(
                requested_name="Shanghai",
                status="resolved",
                city=ResolvedCity(
                    city_key="shanghai",
                    requested_name="Shanghai",
                    display_name="Shanghai",
                    timezone="Asia/Shanghai",
                    latitude=31.22222,
                    longitude=121.45806,
                    country_code="CN",
                    country="China",
                    admin1="Shanghai",
                    reference_unit="C",
                    wunderground_url="https://example.com/shanghai",
                    market_terms=("shanghai",),
                ),
            ),
        ]


class _RecordingCityResolutionService:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def resolve_many(self, requested_names: list[str]) -> list[CityResolutionResult]:
        self.calls.append(list(requested_names))
        return [
            CityResolutionResult(
                requested_name="London",
                status="resolved",
                city=ResolvedCity(
                    city_key="london",
                    requested_name="London",
                    display_name="London",
                    timezone="Europe/London",
                    latitude=51.5072,
                    longitude=-0.1276,
                    country_code="GB",
                    country="United Kingdom",
                    admin1="England",
                    reference_unit="C",
                    wunderground_url="https://example.com/london",
                    market_terms=("london",),
                ),
            ),
        ]


class _FakeMixedResolutionGlobalSearchSource:
    def public_search(self, **kwargs):
        assert kwargs["events_status"] == "active"
        query = kwargs["query"]
        if query not in {"highest temperature", "temperature in", "temperature", "weather"}:
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-1",
                    "slug": "london-high-apr-1",
                    "title": "Highest temperature in London on April 1, 2026",
                    "resolutionSource": "https://www.wunderground.com/history/daily/gb/london/EGLC",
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
                            "question": "22C or higher",
                            "clobTokenIds": '["yes-token-2","no-token-2"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.15",
                            "bestAsk": "0.19",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                },
                {
                    "id": "event-2",
                    "slug": "shanghai-high-apr-1",
                    "title": "Highest temperature in Shanghai on April 1, 2026",
                    "resolutionSource": "https://www.weather.gov/wrh/timeseries?site=ZSPD",
                    "endDate": "2026-04-01T12:00:00Z",
                    "markets": [
                        {
                            "id": "market-3",
                            "conditionId": "condition-3",
                            "question": "18C",
                            "clobTokenIds": '["yes-token-3","no-token-3"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.25",
                            "bestAsk": "0.29",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                        {
                            "id": "market-4",
                            "conditionId": "condition-4",
                            "question": "19C or higher",
                            "clobTokenIds": '["yes-token-4","no-token-4"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.18",
                            "bestAsk": "0.22",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                },
            ]
        }

    def list_events(self, *, active_only: bool = True, limit: int = 100, offset: int = 0):
        assert active_only is True
        assert limit == 200
        assert offset == 0
        return []


class _SequencedOpenMeteoProvider:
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


class _FakeSearchSourceWithNonWuEvent:
    def public_search(self, **kwargs):
        assert kwargs["query"] == "London"
        return {
            "events": [
                {
                    "id": "event-1",
                    "slug": "london-high-apr-1",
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
                            "question": "22C or higher",
                            "clobTokenIds": '["yes-token-2","no-token-2"]',
                            "outcomes": '["Yes","No"]',
                            "bestBid": "0.15",
                            "bestAsk": "0.19",
                            "tickSize": "0.01",
                            "minOrderSize": "1",
                            "active": True,
                        },
                    ],
                }
            ]
        }


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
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


def test_temperature_paper_automation_service_runs_end_to_end() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=_strategy_config(),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=2,
        run_id="automation-paper-1",
        export_replay_dataset=False,
    )

    assert len(result.city_results) == 1
    assert result.city_results[0].status == "resolved"
    assert result.eligible_event_count == 1
    assert len(result.catalog_snapshots) == 1
    assert result.session_result is not None
    assert len(result.session_result.step_results) == 2
    assert provider.call_count == 2
    assert result.session_result.run.active_city_keys == ["london"]


def test_temperature_paper_automation_service_keeps_blacklisted_target_city_in_city_search_discovery() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=["london"],
                blacklist_cities=["london"],
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-city-search-blacklist-1",
        export_replay_dataset=False,
    )

    assert len(result.city_results) == 1
    assert result.city_results[0].requested_name == "london"
    assert result.eligible_event_count == 1
    assert len(result.catalog_snapshots) == 1
    assert result.session_result is not None
    assert result.session_result.run.active_city_keys == ["london"]


def test_temperature_paper_automation_service_prefers_global_scan_when_supported() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeGlobalSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(target_cities=["ignored-city"], global_top_k_buckets=10),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-1",
        export_replay_dataset=False,
    )

    assert {city_result.requested_name for city_result in result.city_results} == {"London", "Shanghai"}
    assert result.eligible_event_count == 2
    assert len(result.catalog_snapshots) == 2


def test_temperature_paper_automation_service_keeps_blacklisted_cities_in_global_scan_discovery() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeGlobalSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=[],
                blacklist_cities=["Shanghai"],
                global_top_k_buckets=10,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-blacklist-1",
        export_replay_dataset=False,
    )

    assert {city_result.requested_name for city_result in result.city_results} == {"London", "Shanghai"}
    assert result.eligible_event_count == 2
    assert len(result.catalog_snapshots) == 2
    assert result.session_result is not None
    assert result.session_result.run.active_city_keys == ["london", "shanghai"]


def test_temperature_paper_automation_service_discovers_breakout_universe_from_wunderground_payloads_only() -> None:
    city_resolution_service = _RecordingCityResolutionService()
    service = TemperaturePaperAutomationService(
        city_resolution_service=city_resolution_service,
        catalog_service=TemperatureMarketCatalogService(
            search_source=_FakeMixedResolutionGlobalSearchSource()
        ),
        session_service=TemperaturePaperSessionService(fill_model=PaperFillModel.NO_FILL),
    )

    result = service.discover_breakout_universe(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(target_cities=["ignored-city"], global_top_k_buckets=10),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(buy_yes=False, buy_no=True),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert city_resolution_service.calls == [["London"]]
    assert [city_result.requested_name for city_result in result.city_results] == ["London"]
    assert [event.city_key for event in result.eligible_events] == ["london"]
    assert len(result.catalog_snapshots) == 1


def test_temperature_paper_automation_service_merges_public_search_with_list_event_supplements() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(
            search_source=_FakeGlobalSearchSourceWithSupplementalListEvent()
        ),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(target_cities=["ignored-city"], global_top_k_buckets=10),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-merged-1",
        export_replay_dataset=False,
    )

    assert {city_result.requested_name for city_result in result.city_results} == {"London", "Shanghai"}
    assert result.eligible_event_count == 2
    assert len(result.catalog_snapshots) == 2


def test_temperature_paper_automation_service_filters_out_future_events_by_default() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeGlobalSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=["ignored-city"],
                global_top_k_buckets=10,
                max_days_ahead=0,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-same-day",
        export_replay_dataset=False,
    )

    assert result.eligible_event_count == 2

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=["ignored-city"],
                global_top_k_buckets=10,
                max_days_ahead=0,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 2, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-same-day-future",
        export_replay_dataset=False,
    )

    assert result.eligible_event_count == 0
    assert result.session_result is None


def test_temperature_paper_automation_service_excludes_future_day_events_for_buy_no() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeGlobalSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=["ignored-city"],
                global_top_k_buckets=10,
                max_days_ahead=0,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(buy_yes=False, buy_no=True),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 3, 31, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-future-day-buy-no",
        export_replay_dataset=False,
    )

    assert result.eligible_event_count == 0
    assert result.session_result is None


def test_temperature_paper_automation_service_excludes_future_day_events_even_when_max_days_ahead_is_enabled() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeGlobalSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=["ignored-city"],
                global_top_k_buckets=10,
                max_days_ahead=1,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 3, 31, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-future-day-disabled",
        export_replay_dataset=False,
    )

    assert result.eligible_event_count == 0
    assert result.session_result is None


def test_temperature_paper_automation_service_can_disable_yes_chain_entirely() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeGlobalCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeGlobalSearchSource()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=TemperatureStrategyConfig(
            universe=TemperatureUniverseConfig(
                target_cities=["ignored-city"],
                global_top_k_buckets=10,
                max_days_ahead=1,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(buy_yes=False, buy_no=False),
            risk=TemperatureRiskConfig(),
            runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
        ),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=1,
        run_id="automation-global-no-yes-chain",
        export_replay_dataset=False,
    )

    assert result.eligible_event_count == 0
    assert result.session_result is None


def test_temperature_paper_automation_service_filters_out_non_wunderground_events() -> None:
    provider = _SequencedOpenMeteoProvider(["21.0", "22.0"])
    service = TemperaturePaperAutomationService(
        city_resolution_service=_FakeCityResolutionService(),
        catalog_service=TemperatureMarketCatalogService(search_source=_FakeSearchSourceWithNonWuEvent()),
        session_service=TemperaturePaperSessionService(
            fill_model=PaperFillModel.NO_FILL,
            forecast_cycle_builder=TemperatureForecastCycleBuilder(
                forecast_service=TemperatureForecastPipelineService(
                    registry=ForecastProviderRegistry([provider])
                )
            ),
        ),
    )

    result = service.run_once(
        strategy_config=_strategy_config(),
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        step_count=2,
        run_id="automation-paper-non-wu",
        export_replay_dataset=False,
    )

    assert len(result.city_results) == 1
    assert result.city_results[0].status == "resolved"
    assert result.eligible_event_count == 0
    assert len(result.catalog_snapshots) == 1
    assert result.catalog_snapshots[0].eligible_events == []
    assert len(result.catalog_snapshots[0].rejected_events) == 1
    assert result.catalog_snapshots[0].rejected_events[0].reason.value == "unsupported_resolution_source"
    assert result.session_result is None
    assert provider.call_count == 0
