from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from pm_path_arb.config.models import AppConfig, PolymarketConfig, RuntimeConfig, TradingConfig
from pm_path_arb.config.settings import EnvSettings


def _load_optional_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return data if isinstance(data, dict) else {}


def load_runtime_config(
    config_dir: Path | None = None,
    *,
    env_settings: EnvSettings | None = None,
) -> RuntimeConfig:
    settings = env_settings or EnvSettings()
    resolved_dir = config_dir or Path.cwd() / "configs"
    app_overrides = _load_optional_yaml(resolved_dir / "app.yaml")
    app_defaults = AppConfig(
        environment=settings.app_env,
        log_level=settings.app_log_level,
        polymarket=PolymarketConfig(
            chain_id=settings.polymarket_chain_id,
            gamma_host=settings.polymarket_gamma_host,
            clob_host=settings.polymarket_clob_host,
            data_api_host=settings.polymarket_data_api_host,
            signature_type=settings.polymarket_signature_type,
            builder_code=settings.polymarket_builder_code,
        ),
    )
    app_data = app_defaults.model_dump(mode="python")
    polymarket_overrides = app_overrides.pop("polymarket", None)
    if isinstance(polymarket_overrides, dict):
        app_data["polymarket"].update(polymarket_overrides)
    elif polymarket_overrides is not None:
        app_overrides["polymarket"] = polymarket_overrides
    app_data.update(app_overrides)
    return RuntimeConfig(
        app=AppConfig.model_validate(app_data),
        trading=TradingConfig(
            target_cities=settings.polymarket_target_city_names,
            local_order_time=settings.polymarket_local_order_time_value,
            shares_per_bucket=settings.polymarket_shares_per_bucket,
            order_check_interval_minutes=settings.polymarket_order_check_interval_minutes,
            redeem_check_interval_minutes=settings.polymarket_redeem_check_interval_minutes,
            order_type=settings.polymarket_order_type,
            use_available_balance=settings.polymarket_use_available_balance,
            min_available_balance_to_scan_usd=settings.polymarket_min_available_balance_to_scan_usd,
            min_cash_buffer_usd=settings.polymarket_min_cash_buffer_usd,
            portfolio_limit=settings.polymarket_portfolio_limit,
            portfolio_offset=settings.polymarket_portfolio_offset,
            market_page_size=settings.polymarket_market_page_size,
            market_max_pages=settings.polymarket_market_max_pages,
            max_reprices_per_run=settings.polymarket_max_reprices_per_run,
            reprice_drift_ticks=settings.polymarket_reprice_drift_ticks,
            tick_improvement=settings.polymarket_tick_improvement,
            daemon_poll_interval_seconds=settings.polymarket_daemon_poll_interval_seconds,
            city_resolution_cache_json=settings.polymarket_city_resolution_cache_json,
            city_schedule_state_json=settings.polymarket_city_schedule_state_json,
        ),
    )
