from __future__ import annotations

"""Legacy weather strategy stack.

This module preserves the original Wunderground-driven trading stack for
inspection and compatibility only. New development must target the
`pm_path_arb.temperature` package instead.
"""

from dataclasses import dataclass

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.infra.polymarket.clob_public import ClobPublicClientAdapter
from pm_path_arb.infra.polymarket.clob_trading import ClobTradingClientAdapter
from pm_path_arb.infra.polymarket.data_api import PolymarketDataApiClientAdapter
from pm_path_arb.infra.polymarket.gamma import GammaClientAdapter
from pm_path_arb.infra.polymarket.relayer import PolymarketRelayerClientAdapter
from pm_path_arb.infra.storage.redemption import FileRedemptionTaskStore
from pm_path_arb.live.settlement import SettlementWatcherService
from pm_path_arb.live.settlement_ops import SettlementOperationsService
from pm_path_arb.portfolio.live import LivePortfolioService
from pm_path_arb.weather.cities import CityResolutionService, FileCityResolutionCache
from pm_path_arb.weather.discovery import WeatherMarketDiscoveryService
from pm_path_arb.weather.orders import PassiveBuyOrderManager
from pm_path_arb.weather.service import WeatherTradingService
from pm_path_arb.weather.signals import TemperatureSignalService
from pm_path_arb.weather.state import FileCityScheduleStore
from pm_path_arb.weather.wunderground import WundergroundTemperatureProvider


@dataclass(slots=True)
class LivePolymarketStack:
    trading_client: ClobTradingClientAdapter
    public_client: ClobPublicClientAdapter
    gamma_client: GammaClientAdapter
    data_api_client: PolymarketDataApiClientAdapter
    relayer_client: PolymarketRelayerClientAdapter
    portfolio_service: LivePortfolioService
    settlement_service: SettlementWatcherService
    settlement_ops: SettlementOperationsService
    weather_service: WeatherTradingService


def build_live_polymarket_stack(context: BootstrapContext) -> LivePolymarketStack:
    if context.wallet_context is None:
        raise ConfigurationError("wallet context is required for live Polymarket operations")

    runtime_config = context.runtime_config
    trading_client = ClobTradingClientAdapter(
        host=runtime_config.app.polymarket.clob_host,
        chain_id=runtime_config.app.polymarket.chain_id,
        wallet_context=context.wallet_context,
        credential_store=context.auth_store,
    )
    public_client = ClobPublicClientAdapter(runtime_config.app.polymarket.clob_host)
    gamma_client = GammaClientAdapter(runtime_config.app.polymarket.gamma_host)
    data_api_client = PolymarketDataApiClientAdapter(runtime_config.app.polymarket.data_api_host)
    relayer_client = PolymarketRelayerClientAdapter(
        host=context.env_settings.polymarket_relayer_host,
        chain_id=runtime_config.app.polymarket.chain_id,
        wallet_context=context.wallet_context,
        builder_api_key=context.env_settings.polymarket_builder_api_key,
        builder_api_secret=context.env_settings.polymarket_builder_secret,
        builder_api_passphrase=context.env_settings.polymarket_builder_passphrase,
    )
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
        poll_interval_seconds=max(runtime_config.trading.redeem_check_interval_minutes, 0) * 60,
        max_retries=context.env_settings.polymarket_automation_redeem_max_retries,
        backoff_seconds=context.env_settings.polymarket_automation_redeem_backoff_seconds,
        portfolio_limit=min(runtime_config.trading.portfolio_limit, 100),
        portfolio_offset=runtime_config.trading.portfolio_offset,
    )
    settlement_ops = SettlementOperationsService(
        trading_client=trading_client,
        relayer_client=relayer_client,
    )
    weather_service = WeatherTradingService(
        trading_config=runtime_config.trading,
        portfolio_service=portfolio_service,
        trading_client=trading_client,
        city_resolution_service=CityResolutionService(
            cache=FileCityResolutionCache(runtime_config.trading.city_resolution_cache_json),
            logger=context.logger,
        ),
        schedule_store=FileCityScheduleStore(runtime_config.trading.city_schedule_state_json),
        discovery_service=WeatherMarketDiscoveryService(
            gamma_client=gamma_client,
            market_page_size=runtime_config.trading.market_page_size,
            market_max_pages=runtime_config.trading.market_max_pages,
            logger=context.logger,
        ),
        temperature_provider=WundergroundTemperatureProvider(),
        signal_service=TemperatureSignalService(),
        order_manager=PassiveBuyOrderManager(
            trading_client=trading_client,
            public_client=public_client,
            logger=context.logger,
        ),
        logger=context.logger,
    )
    return LivePolymarketStack(
        trading_client=trading_client,
        public_client=public_client,
        gamma_client=gamma_client,
        data_api_client=data_api_client,
        relayer_client=relayer_client,
        portfolio_service=portfolio_service,
        settlement_service=settlement_service,
        settlement_ops=settlement_ops,
        weather_service=weather_service,
    )
