from __future__ import annotations

from datetime import time
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from pm_path_arb.common.types import SignatureType


class PolymarketConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chain_id: int = 137
    gamma_host: str
    clob_host: str
    data_api_host: str = "https://data-api.polymarket.com"
    signature_type: SignatureType = SignatureType.PROXY_WALLET
    builder_code: str | None = None


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app_name: str = "pm-weather-bot"
    environment: str = "dev"
    log_level: str = "INFO"
    polymarket: PolymarketConfig


class TradingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_cities: list[str] = Field(default_factory=list)
    local_order_time: time = time(hour=2)
    shares_per_bucket: Decimal = Decimal("10")
    order_check_interval_minutes: int = 10
    redeem_check_interval_minutes: int = 30
    order_type: str = "GTC"
    buy_only: bool = True
    hold_to_settlement: bool = True
    use_available_balance: bool = True
    min_available_balance_to_scan_usd: Decimal = Decimal("20")
    min_cash_buffer_usd: Decimal = Decimal("25")
    portfolio_limit: int = 100
    portfolio_offset: int = 0
    market_page_size: int = 200
    market_max_pages: int = 5
    max_reprices_per_run: int = 3
    reprice_drift_ticks: int = 3
    tick_improvement: int = 1
    daemon_poll_interval_seconds: int = 60
    city_resolution_cache_json: str = ".runtime/city_resolution_cache.json"
    city_schedule_state_json: str = ".runtime/city_schedule_state.json"


class RuntimeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    app: AppConfig
    trading: TradingConfig
