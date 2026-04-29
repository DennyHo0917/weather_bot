from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.infra.polymarket.gamma import GammaClientAdapter
from pm_path_arb.temperature import TemperatureStrategyConfig, load_temperature_strategy_config
from pm_path_arb.temperature.catalog import TemperatureMarketCatalogService
from pm_path_arb.temperature.execution import PaperFillModel
from pm_path_arb.temperature.forecast import (
    ForecastProviderRegistry,
    TemperatureEnsembleService,
    TemperatureForecastPipelineService,
    TemperatureOfficialObservationService,
    build_temperature_calibrator,
)
from pm_path_arb.temperature.forecast.providers.accuweather import AccuWeatherForecastProvider
from pm_path_arb.temperature.forecast.providers.climate_reanalyzer import (
    ClimateReanalyzerReferenceProvider,
)
from pm_path_arb.temperature.forecast.providers.ecmwf import EcmwfForecastProvider
from pm_path_arb.temperature.forecast.providers.icon import IconForecastProvider
from pm_path_arb.temperature.forecast.providers.noaa_cdo import NoaaCdoCalibrationProvider
from pm_path_arb.temperature.forecast.providers.noaa_gfs import NoaaGfsForecastProvider
from pm_path_arb.temperature.forecast.providers.open_meteo import OpenMeteoForecastProvider
from pm_path_arb.temperature.forecast.providers.openweather import OpenWeatherForecastProvider
from pm_path_arb.temperature.forecast.providers.tomorrow_io import TomorrowIoForecastProvider
from pm_path_arb.temperature.forecast.providers.tropical_tidbits import (
    TropicalTidbitsReferenceProvider,
)
from pm_path_arb.temperature.forecast.providers.windy import WindyReferenceProvider
from pm_path_arb.temperature.orchestration import (
    TemperatureForecastCycleBuilder,
    TemperaturePaperAutomationService,
    TemperaturePaperRuntime,
    TemperaturePaperSessionService,
)
from pm_path_arb.temperature.persistence import (
    FileDecisionLogStore,
    FileExecutionJournalStore,
    FileTemperatureRunStateStore,
    FileTemperatureSnapshotStore,
)
from pm_path_arb.temperature.replay import FileTemperatureReplayDataset
from pm_path_arb.temperature.types import TemperatureRuntimeMode
from pm_path_arb.weather.cities import CityResolutionService, FileCityResolutionCache

_IMPLEMENTED_FORECAST_PROVIDERS = {
    "accuweather": AccuWeatherForecastProvider,
    "climate_reanalyzer": ClimateReanalyzerReferenceProvider,
    "ecmwf": EcmwfForecastProvider,
    "icon": IconForecastProvider,
    "noaa_cdo": NoaaCdoCalibrationProvider,
    "noaa_gfs": NoaaGfsForecastProvider,
    "open_meteo": OpenMeteoForecastProvider,
    "openweather": OpenWeatherForecastProvider,
    "tomorrow_io": TomorrowIoForecastProvider,
    "tropical_tidbits": TropicalTidbitsReferenceProvider,
    "windy": WindyReferenceProvider,
}


@dataclass(slots=True)
class TemperaturePaperStack:
    strategy_config: TemperatureStrategyConfig
    city_resolution_service: CityResolutionService
    gamma_client: GammaClientAdapter
    catalog_service: TemperatureMarketCatalogService
    forecast_registry: ForecastProviderRegistry
    forecast_service: TemperatureForecastPipelineService
    forecast_cycle_builder: TemperatureForecastCycleBuilder
    decision_log_store: FileDecisionLogStore | None
    execution_journal_store: FileExecutionJournalStore | None
    run_state_store: FileTemperatureRunStateStore | None
    snapshot_store: FileTemperatureSnapshotStore | None
    replay_dataset_store: FileTemperatureReplayDataset | None
    runtime: TemperaturePaperRuntime
    session_service: TemperaturePaperSessionService
    automation_service: TemperaturePaperAutomationService


def build_temperature_forecast_registry(
    provider_ids: list[str],
    *,
    http_client: httpx.Client | None = None,
    env_settings: EnvSettings | None = None,
) -> ForecastProviderRegistry:
    settings = env_settings or EnvSettings()
    missing = [provider_id for provider_id in provider_ids if provider_id not in _IMPLEMENTED_FORECAST_PROVIDERS]
    if missing:
        raise ConfigurationError(
            "temperature runtime does not yet implement forecast providers: "
            + ", ".join(sorted(missing))
        )
    providers = []
    for provider_id in provider_ids:
        provider_cls = _IMPLEMENTED_FORECAST_PROVIDERS[provider_id]
        kwargs = {"http_client": http_client}
        if provider_id == "tomorrow_io":
            kwargs["api_key"] = settings.polymarket_tomorrow_api_key
        elif provider_id == "openweather":
            kwargs["api_key"] = settings.polymarket_openweather_api_key
        elif provider_id == "accuweather":
            kwargs["api_key"] = settings.polymarket_accuweather_api_key
        elif provider_id == "noaa_cdo":
            kwargs["api_token"] = settings.polymarket_noaa_cdo_api_token
        providers.append(provider_cls(**kwargs))
    return ForecastProviderRegistry(providers)


def build_temperature_ensemble_service(
    strategy_config: TemperatureStrategyConfig,
) -> TemperatureEnsembleService:
    calibrator = build_temperature_calibrator(strategy_config.forecast.calibration_table_json)
    return TemperatureEnsembleService(calibrator=calibrator)


def resolve_temperature_runtime_root(strategy_config: TemperatureStrategyConfig) -> Path | None:
    roots: list[Path] = []
    runtime = strategy_config.runtime
    if runtime.decision_log_jsonl is not None:
        roots.append(runtime.decision_log_jsonl.parent.resolve())
    if runtime.snapshot_dir is not None:
        roots.append(runtime.snapshot_dir.parent.resolve())
    if runtime.replay_dataset_dir is not None:
        roots.append(runtime.replay_dataset_dir.parent.resolve())
    unique_roots = []
    seen: set[Path] = set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        unique_roots.append(root)
    if not unique_roots:
        return None
    if len(unique_roots) > 1:
        raise ConfigurationError(
            "temperature runtime artifact paths must share the same parent root directory"
        )
    return unique_roots[0]


def build_temperature_paper_stack(
    context: BootstrapContext,
    *,
    forecast_http_client: httpx.Client | None = None,
) -> TemperaturePaperStack:
    strategy_config = load_temperature_strategy_config(env_settings=context.env_settings)
    if strategy_config.runtime.mode is not TemperatureRuntimeMode.PAPER:
        raise ConfigurationError("temperature app stack currently supports paper mode only")

    gamma_client = GammaClientAdapter(context.runtime_config.app.polymarket.gamma_host)
    city_resolution_service = CityResolutionService(
        cache=FileCityResolutionCache(context.env_settings.polymarket_city_resolution_cache_json),
        logger=context.logger,
    )
    catalog_service = TemperatureMarketCatalogService(search_source=gamma_client)
    forecast_registry = build_temperature_forecast_registry(
        strategy_config.forecast.providers,
        http_client=forecast_http_client,
        env_settings=context.env_settings,
    )
    runtime_root = resolve_temperature_runtime_root(strategy_config)
    observation_service = TemperatureOfficialObservationService(
        http_client=forecast_http_client,
        cache_path=(
            None if runtime_root is None else runtime_root / "state" / "official_observation_cache.json"
        ),
        observation_audit_jsonl=strategy_config.runtime.observation_audit_jsonl,
        supplementary_observation_sources=tuple(
            strategy_config.forecast.supplementary_observation_sources
        ),
        supplementary_observation_timeout_seconds=(
            strategy_config.forecast.supplementary_observation_timeout_seconds
        ),
        supplementary_observation_alert_delta_c=(
            strategy_config.forecast.supplementary_observation_alert_delta_c
        ),
    )
    forecast_service = TemperatureForecastPipelineService(
        registry=forecast_registry,
        ensemble_service=build_temperature_ensemble_service(strategy_config),
        observation_service=observation_service,
        logger=context.logger,
    )
    forecast_cycle_builder = TemperatureForecastCycleBuilder(forecast_service=forecast_service)

    decision_log_store = None
    if strategy_config.runtime.decision_log_jsonl is not None:
        decision_log_store = FileDecisionLogStore(strategy_config.runtime.decision_log_jsonl)

    execution_journal_store = (
        FileExecutionJournalStore(runtime_root / "execution")
        if runtime_root is not None
        else None
    )
    run_state_store = (
        FileTemperatureRunStateStore(runtime_root / "state")
        if runtime_root is not None
        else None
    )
    snapshot_store = (
        FileTemperatureSnapshotStore(strategy_config.runtime.snapshot_dir)
        if strategy_config.runtime.snapshot_dir is not None
        else None
    )
    replay_dataset_store = (
        FileTemperatureReplayDataset(strategy_config.runtime.replay_dataset_dir)
        if strategy_config.runtime.replay_dataset_dir is not None
        else None
    )
    runtime = TemperaturePaperRuntime(
        decision_log_store=decision_log_store,
        run_state_store=run_state_store,
        snapshot_store=snapshot_store,
    )
    session_service = TemperaturePaperSessionService(
        runtime=runtime,
        replay_dataset_store=replay_dataset_store,
        decision_log_store=decision_log_store,
        execution_journal_store=execution_journal_store,
        fill_model=PaperFillModel.TOP_OF_BOOK,
        forecast_cycle_builder=forecast_cycle_builder,
    )
    automation_service = TemperaturePaperAutomationService(
        city_resolution_service=city_resolution_service,
        catalog_service=catalog_service,
        session_service=session_service,
        logger=context.logger,
    )
    return TemperaturePaperStack(
        strategy_config=strategy_config,
        city_resolution_service=city_resolution_service,
        gamma_client=gamma_client,
        catalog_service=catalog_service,
        forecast_registry=forecast_registry,
        forecast_service=forecast_service,
        forecast_cycle_builder=forecast_cycle_builder,
        decision_log_store=decision_log_store,
        execution_journal_store=execution_journal_store,
        run_state_store=run_state_store,
        snapshot_store=snapshot_store,
        replay_dataset_store=replay_dataset_store,
        runtime=runtime,
        session_service=session_service,
        automation_service=automation_service,
    )
