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
                    "resolutionSource": "https://example.com/station",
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


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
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
        now=datetime.now(UTC),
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
    assert result.session_result.step_results[0].outputs[0].cycle_input.forecast_snapshot.providers[0].high_c == Decimal(
        "21.0"
    )
