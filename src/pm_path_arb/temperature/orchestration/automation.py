from __future__ import annotations

from datetime import datetime

from pydantic import Field

from pm_path_arb.temperature.catalog import CatalogCityContext, CatalogSnapshot, TemperatureMarketCatalogService
from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import TemperatureCityProfile, TemperatureRun
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.orchestration.session import (
    TemperaturePaperSessionResult,
    TemperaturePaperSessionService,
)
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot
from pm_path_arb.weather.models import CityResolutionResult, ResolvedCity


class TemperatureAutomationCityResult(TemperatureBaseModel):
    requested_name: str
    status: str
    warnings: list[str] = Field(default_factory=list)
    city_profile: TemperatureCityProfile | None = None


class TemperaturePaperAutomationResult(TemperatureBaseModel):
    city_results: list[TemperatureAutomationCityResult] = Field(default_factory=list)
    catalog_snapshots: list[CatalogSnapshot] = Field(default_factory=list)
    eligible_event_count: int = 0
    session_result: TemperaturePaperSessionResult | None = None

    @property
    def run(self) -> TemperatureRun | None:
        if self.session_result is None:
            return None
        return self.session_result.run


class TemperatureCityProfileMapper:
    @staticmethod
    def from_resolved_city(city: ResolvedCity) -> TemperatureCityProfile:
        return TemperatureCityProfile(
            city_key=city.city_key,
            requested_name=city.requested_name,
            display_name=city.display_name,
            timezone=city.timezone,
            latitude=city.latitude,
            longitude=city.longitude,
            country_code=city.country_code,
            country=city.country,
            admin1=city.admin1,
            market_terms=city.market_terms,
        )

    @staticmethod
    def to_catalog_context(city: TemperatureCityProfile) -> CatalogCityContext:
        return CatalogCityContext(
            city_key=city.city_key,
            display_name=city.display_name,
            timezone=city.timezone,
            search_terms=city.market_terms,
        )


class TemperaturePaperAutomationService:
    def __init__(
        self,
        *,
        city_resolution_service,
        catalog_service: TemperatureMarketCatalogService,
        session_service: TemperaturePaperSessionService,
        city_mapper: TemperatureCityProfileMapper | None = None,
    ) -> None:
        self._city_resolution_service = city_resolution_service
        self._catalog_service = catalog_service
        self._session_service = session_service
        self._city_mapper = city_mapper or TemperatureCityProfileMapper()

    def run_once(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        now: datetime,
        step_count: int,
        run_id: str | None = None,
        export_replay_dataset: bool = True,
        limit_per_type: int = 25,
        initial_ledger: PaperExecutionLedger | None = None,
        initial_exposure: TemperatureExposureSnapshot | None = None,
    ) -> TemperaturePaperAutomationResult:
        resolution_results = self._city_resolution_service.resolve_many(
            strategy_config.universe.target_cities
        )
        city_results: list[TemperatureAutomationCityResult] = []
        cities_by_key: dict[str, TemperatureCityProfile] = {}

        for result in resolution_results:
            city_profile = None
            if result.city is not None and result.status == "resolved":
                city_profile = self._city_mapper.from_resolved_city(result.city)
                cities_by_key[city_profile.city_key] = city_profile
            city_results.append(
                TemperatureAutomationCityResult(
                    requested_name=result.requested_name,
                    status=result.status,
                    warnings=list(result.warnings),
                    city_profile=city_profile,
                )
            )

        snapshots: list[CatalogSnapshot] = []
        eligible_events = []
        for city in cities_by_key.values():
            snapshot = self._catalog_service.discover_city_events(
                self._city_mapper.to_catalog_context(city),
                limit_per_type=limit_per_type,
            )
            snapshots.append(snapshot)
            eligible_events.extend(snapshot.eligible_events)

        session_result = None
        if eligible_events:
            session_result = self._session_service.run_forecast_t1_session(
                strategy_config=strategy_config,
                events=eligible_events,
                cities_by_key=cities_by_key,
                now=now,
                step_count=step_count,
                run_id=run_id,
                export_replay_dataset=export_replay_dataset,
                initial_ledger=initial_ledger,
                initial_exposure=initial_exposure,
            )

        return TemperaturePaperAutomationResult(
            city_results=city_results,
            catalog_snapshots=snapshots,
            eligible_event_count=len(eligible_events),
            session_result=session_result,
        )
