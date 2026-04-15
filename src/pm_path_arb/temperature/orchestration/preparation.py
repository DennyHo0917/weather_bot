from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast import (
    ForecastRequest,
    TemperatureForecastAlignmentService,
    TemperatureForecastPipelineService,
)
from pm_path_arb.temperature.models import TemperatureCityProfile, TemperatureMarketEvent
from pm_path_arb.temperature.orchestration.scheduler import TemperaturePaperCycleInput


class TemperatureForecastCycleBuilder:
    def __init__(
        self,
        *,
        forecast_service: TemperatureForecastPipelineService,
        alignment_service: TemperatureForecastAlignmentService | None = None,
    ) -> None:
        self._forecast_service = forecast_service
        self._alignment_service = alignment_service or TemperatureForecastAlignmentService()

    def build_cycle_input(
        self,
        *,
        event: TemperatureMarketEvent,
        city: TemperatureCityProfile,
        forecast: TemperatureForecastConfig,
        now: datetime,
        remaining_t1_cycles: int | None = None,
        fee_rate_bps: Decimal = Decimal("0"),
        require_primary_ensemble: bool = True,
        official_observation_only: bool = False,
        log_official_warnings: bool = True,
    ) -> TemperaturePaperCycleInput:
        self._validate_city_alignment(event=event, city=city)
        alignment = self._alignment_service.resolve(
            city=city,
            resolution_source=event.resolution_source,
        )
        ensemble_result = self._forecast_service.fetch_and_build(
            request=ForecastRequest(
                city_key=city.city_key,
                display_name=city.display_name,
                timezone=city.timezone,
                target_date=event.target_date,
                latitude=alignment.latitude,
                longitude=alignment.longitude,
                resolution_source=event.resolution_source,
                contract_alignment_mode=alignment.contract_alignment_mode,
                alignment_metadata=alignment.metadata,
                metadata={
                    "market_event_id": event.market_event_id,
                    "event_slug": event.event_slug,
                },
            ),
            config=forecast,
            built_at=now,
            require_primary_ensemble=require_primary_ensemble,
            official_observation_only=official_observation_only,
            log_official_warnings=log_official_warnings,
        )
        return TemperaturePaperCycleInput(
            event=event,
            distribution=ensemble_result.distribution,
            forecast_snapshot=ensemble_result.forecast_snapshot,
            city_profile=city,
            remaining_t1_cycles=remaining_t1_cycles,
            fee_rate_bps=fee_rate_bps,
        )

    def build_cycle_inputs(
        self,
        *,
        events: list[TemperatureMarketEvent],
        cities_by_key: dict[str, TemperatureCityProfile],
        forecast: TemperatureForecastConfig,
        now: datetime,
        remaining_t1_cycles_by_event: dict[str, int] | None = None,
        fee_rate_bps_by_event: dict[str, Decimal] | None = None,
        require_primary_ensemble: bool = True,
        official_observation_only: bool = False,
        log_official_warnings: bool = True,
    ) -> list[TemperaturePaperCycleInput]:
        cycle_inputs: list[TemperaturePaperCycleInput] = []
        for event in events:
            try:
                city = cities_by_key[event.city_key]
            except KeyError as exc:
                raise ConfigurationError(f"missing city profile for event city_key={event.city_key}") from exc
            cycle_inputs.append(
                self.build_cycle_input(
                    event=event,
                    city=city,
                    forecast=forecast,
                    now=now,
                    remaining_t1_cycles=(
                        None
                        if remaining_t1_cycles_by_event is None
                        else remaining_t1_cycles_by_event.get(event.market_event_id)
                    ),
                    fee_rate_bps=(
                        Decimal("0")
                        if fee_rate_bps_by_event is None
                        else fee_rate_bps_by_event.get(event.market_event_id, Decimal("0"))
                    ),
                    require_primary_ensemble=require_primary_ensemble,
                    official_observation_only=official_observation_only,
                    log_official_warnings=log_official_warnings,
                )
            )
        return cycle_inputs

    @staticmethod
    def _validate_city_alignment(*, event: TemperatureMarketEvent, city: TemperatureCityProfile) -> None:
        if event.city_key != city.city_key:
            raise ConfigurationError(
                f"city profile mismatch for event {event.market_event_id}: "
                f"{event.city_key} != {city.city_key}"
            )
        if event.timezone != city.timezone:
            raise ConfigurationError(
                f"timezone mismatch for event {event.market_event_id}: "
                f"{event.timezone} != {city.timezone}"
            )
