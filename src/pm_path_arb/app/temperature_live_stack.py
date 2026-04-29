from __future__ import annotations

from dataclasses import dataclass

import httpx

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.temperature_paper_stack import (
    build_temperature_ensemble_service,
    build_temperature_forecast_registry,
    resolve_temperature_runtime_root,
)
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.infra.polymarket.clob_public import ClobPublicClientAdapter
from pm_path_arb.infra.polymarket.clob_trading import ClobTradingClientAdapter
from pm_path_arb.infra.polymarket.data_api import PolymarketDataApiClientAdapter
from pm_path_arb.infra.polymarket.gamma import GammaClientAdapter
from pm_path_arb.infra.polymarket.relayer import PolymarketRelayerClientAdapter
from pm_path_arb.infra.storage.redemption import FileRedemptionTaskStore
from pm_path_arb.live import SettlementOperationsService, SettlementWatcherService
from pm_path_arb.portfolio.live import LivePortfolioService
from pm_path_arb.temperature import TemperatureStrategyConfig, load_temperature_strategy_config
from pm_path_arb.temperature.catalog import TemperatureMarketCatalogService
from pm_path_arb.temperature.execution import TemperatureLiveExecutionExecutor
from pm_path_arb.temperature.forecast import (
    ForecastProviderRegistry,
    TemperatureForecastPipelineService,
    TemperatureOfficialObservationService,
)
from pm_path_arb.temperature.orchestration import (
    TemperatureForecastCycleBuilder,
    TemperatureLiveRuntime,
    TemperaturePaperAutomationService,
    TemperaturePaperSessionService,
)
from pm_path_arb.temperature.persistence import (
    FileDecisionLogStore,
    FileExecutionJournalStore,
    FileTemperatureRunStateStore,
    FileTemperatureSnapshotStore,
)
from pm_path_arb.temperature.portfolio import (
    TemperatureLivePortfolioReconciliationService,
    TemperatureObservationResolutionService,
    TemperatureSettlementFeedbackService,
)
from pm_path_arb.temperature.replay import FileTemperatureReplayDataset
from pm_path_arb.temperature.types import TemperatureRuntimeMode
from pm_path_arb.weather.cities import CityResolutionService, FileCityResolutionCache


def _is_temperature_position(position) -> bool:
    event_slug = getattr(position, "event_slug", None)
    if isinstance(event_slug, str) and event_slug.strip().casefold().startswith("highest-temperature-in-"):
        return True
    title = getattr(position, "title", None)
    if isinstance(title, str) and title.strip().casefold().startswith("highest temperature in "):
        return True
    return False


@dataclass(slots=True)
class TemperatureLiveStack:
    strategy_config: TemperatureStrategyConfig
    city_resolution_service: CityResolutionService
    gamma_client: GammaClientAdapter
    trading_client: ClobTradingClientAdapter
    public_client: ClobPublicClientAdapter
    data_api_client: PolymarketDataApiClientAdapter
    relayer_client: PolymarketRelayerClientAdapter
    portfolio_service: LivePortfolioService
    settlement_service: SettlementWatcherService
    settlement_ops: SettlementOperationsService
    catalog_service: TemperatureMarketCatalogService
    forecast_registry: ForecastProviderRegistry
    forecast_service: TemperatureForecastPipelineService
    forecast_cycle_builder: TemperatureForecastCycleBuilder
    decision_log_store: FileDecisionLogStore | None
    execution_journal_store: FileExecutionJournalStore | None
    run_state_store: FileTemperatureRunStateStore | None
    snapshot_store: FileTemperatureSnapshotStore | None
    replay_dataset_store: FileTemperatureReplayDataset | None
    runtime: TemperatureLiveRuntime
    execution_backend: TemperatureLiveExecutionExecutor
    live_reconciliation_service: TemperatureLivePortfolioReconciliationService
    observation_resolution_service: TemperatureObservationResolutionService
    settlement_feedback_service: TemperatureSettlementFeedbackService
    session_service: TemperaturePaperSessionService
    automation_service: TemperaturePaperAutomationService


def ensure_temperature_live_api_credentials(
    trading_client: ClobTradingClientAdapter,
    *,
    nonce: int | None = None,
) -> None:
    if trading_client.load_api_credentials() is not None:
        return
    trading_client.create_or_derive_api_credentials(nonce=nonce)


def build_temperature_live_stack(
    context: BootstrapContext,
    *,
    forecast_http_client: httpx.Client | None = None,
) -> TemperatureLiveStack:
    if context.wallet_context is None:
        raise ConfigurationError("wallet context is required for temperature live runtime")

    strategy_config = load_temperature_strategy_config(env_settings=context.env_settings)
    if strategy_config.runtime.mode is not TemperatureRuntimeMode.LIVE:
        raise ConfigurationError("temperature live stack requires POLYMARKET_TEMPERATURE_MODE=live")

    trading_client = ClobTradingClientAdapter(
        host=context.runtime_config.app.polymarket.clob_host,
        chain_id=context.runtime_config.app.polymarket.chain_id,
        wallet_context=context.wallet_context,
        credential_store=context.auth_store,
        builder_code=context.runtime_config.app.polymarket.builder_code,
    )
    ensure_temperature_live_api_credentials(
        trading_client,
        nonce=context.env_settings.polymarket_live_nonce,
    )
    public_client = ClobPublicClientAdapter(context.runtime_config.app.polymarket.clob_host)
    data_api_client = PolymarketDataApiClientAdapter(context.runtime_config.app.polymarket.data_api_host)
    relayer_client = PolymarketRelayerClientAdapter(
        host=context.env_settings.polymarket_relayer_host,
        chain_id=context.runtime_config.app.polymarket.chain_id,
        wallet_context=context.wallet_context,
        builder_api_key=context.env_settings.polymarket_builder_api_key,
        builder_api_secret=context.env_settings.polymarket_builder_secret,
        builder_api_passphrase=context.env_settings.polymarket_builder_passphrase,
    )
    gamma_client = GammaClientAdapter(context.runtime_config.app.polymarket.gamma_host)
    portfolio_service = LivePortfolioService(
        wallet_context=context.wallet_context,
        data_api_client=data_api_client,
        trading_client=trading_client,
    )
    settlement_service = SettlementWatcherService(
        portfolio_service=portfolio_service,
        trading_client=trading_client,
        relayer_client=relayer_client,
        task_store=FileRedemptionTaskStore(
            context.env_settings.polymarket_automation_redemption_ledger_json
        ),
        market_status_client=gamma_client,
        position_filter=_is_temperature_position,
        poll_interval_seconds=max(context.env_settings.polymarket_redeem_check_interval_minutes, 0) * 60,
        max_retries=context.env_settings.polymarket_automation_redeem_max_retries,
        backoff_seconds=context.env_settings.polymarket_automation_redeem_backoff_seconds,
        portfolio_limit=min(max(context.runtime_config.trading.portfolio_limit, 1), 100),
        portfolio_offset=max(context.runtime_config.trading.portfolio_offset, 0),
    )
    settlement_ops = SettlementOperationsService(
        trading_client=trading_client,
        relayer_client=relayer_client,
    )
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

    runtime = TemperatureLiveRuntime(
        decision_log_store=decision_log_store,
        run_state_store=run_state_store,
        snapshot_store=snapshot_store,
    )
    execution_backend = TemperatureLiveExecutionExecutor(
        trading_client=trading_client,
        public_client=public_client,
        order_type=context.runtime_config.trading.order_type,
        logger=context.logger,
    )
    live_reconciliation_service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=portfolio_service,
        execution_journal_store=execution_journal_store,
    )
    observation_resolution_service = TemperatureObservationResolutionService(
        execution_journal_store=execution_journal_store,
    )
    settlement_feedback_service = TemperatureSettlementFeedbackService(
        execution_journal_store=execution_journal_store,
    )
    session_service = TemperaturePaperSessionService(
        runtime=runtime,
        replay_dataset_store=replay_dataset_store,
        decision_log_store=decision_log_store,
        execution_journal_store=execution_journal_store,
        execution_backend=execution_backend,
        forecast_cycle_builder=forecast_cycle_builder,
    )
    automation_service = TemperaturePaperAutomationService(
        city_resolution_service=city_resolution_service,
        catalog_service=catalog_service,
        session_service=session_service,
        logger=context.logger,
    )
    return TemperatureLiveStack(
        strategy_config=strategy_config,
        city_resolution_service=city_resolution_service,
        gamma_client=gamma_client,
        trading_client=trading_client,
        public_client=public_client,
        data_api_client=data_api_client,
        relayer_client=relayer_client,
        portfolio_service=portfolio_service,
        settlement_service=settlement_service,
        settlement_ops=settlement_ops,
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
        execution_backend=execution_backend,
        live_reconciliation_service=live_reconciliation_service,
        observation_resolution_service=observation_resolution_service,
        settlement_feedback_service=settlement_feedback_service,
        session_service=session_service,
        automation_service=automation_service,
    )
