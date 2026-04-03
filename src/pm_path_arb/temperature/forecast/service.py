from __future__ import annotations

from datetime import UTC, datetime

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.ensemble import EnsembleBuildResult, TemperatureEnsembleService
from pm_path_arb.temperature.forecast.official_forecasts import TemperatureOfficialForecastService
from pm_path_arb.temperature.forecast.observations import TemperatureOfficialObservationService
from pm_path_arb.temperature.forecast.registry import ForecastProviderRegistry
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderStatus


class TemperatureForecastPipelineService:
    def __init__(
        self,
        *,
        registry: ForecastProviderRegistry,
        ensemble_service: TemperatureEnsembleService | None = None,
        observation_service: TemperatureOfficialObservationService | None = None,
        official_forecast_service: TemperatureOfficialForecastService | None = None,
    ) -> None:
        self._registry = registry
        self._ensemble_service = ensemble_service or TemperatureEnsembleService()
        self._observation_service = observation_service or TemperatureOfficialObservationService()
        self._official_forecast_service = (
            official_forecast_service or TemperatureOfficialForecastService()
        )

    def fetch_and_build(
        self,
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        built_at: datetime | None = None,
    ) -> EnsembleBuildResult:
        fetched_at = built_at or datetime.now(UTC)
        official_observation = self._observation_service.fetch(
            request=request,
            built_at=fetched_at,
        )
        official_forecast = self._official_forecast_service.fetch(
            request=request,
            built_at=fetched_at,
        )
        forecasts: list[ProviderForecast] = []
        for provider in self._registry.require(config.providers):
            try:
                forecasts.append(provider.fetch(request))
            except ExternalApiUnavailableError as exc:
                forecasts.append(
                    ProviderForecast(
                        provider_forecast_id=(
                            f"{provider.provider_id}:{request.city_key}:{request.target_date.isoformat()}:"
                            f"{fetched_at.isoformat()}:failed"
                        ),
                        provider_id=provider.provider_id,
                        provider_kind=provider.provider_kind,
                        provider_name=provider.__class__.__name__,
                        status=ProviderStatus.FAILED,
                        lifecycle_state=ForecastLifecycleState.INVALID,
                        provider_timestamp=None,
                        fetched_at=fetched_at,
                        high_c=None,
                        metadata={
                            "error": str(exc),
                            "resolution_contract_present": request.resolution_source is not None,
                            "resolution_source_name": (
                                None
                                if request.resolution_source is None
                                else request.resolution_source.source_name
                            ),
                            "resolution_source_url": (
                                None if request.resolution_source is None else request.resolution_source.url
                            ),
                            "resolution_station_id": (
                                None
                                if request.resolution_source is None
                                else request.resolution_source.station_id
                            ),
                            "resolution_station_name": (
                                None
                                if request.resolution_source is None
                                else request.resolution_source.station_name
                            ),
                            "contract_alignment_mode": "fetch_failed_before_alignment",
                            "requested_contract_alignment_mode": request.contract_alignment_mode,
                            "alignment_metadata": request.alignment_metadata,
                        },
                    )
                )

        return self._ensemble_service.build(
            city_key=request.city_key,
            target_date=request.target_date,
            providers=forecasts,
            official_observation=official_observation,
            official_forecast=official_forecast,
            config=config,
            built_at=fetched_at,
        )
