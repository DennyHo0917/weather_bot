from __future__ import annotations

import json
import re
from datetime import time
from decimal import Decimal
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from pm_path_arb.common.city_policy import (
    canonical_city_policy_key,
    canonical_city_policy_keys,
    default_conservative_city_keys,
    default_high_accuracy_city_keys,
)
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.types import SignatureType

_ORDER_TIME_PATTERN = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*$")


def _parse_csv_values(raw: str | None) -> list[str]:
    seen: set[str] = set()
    values: list[str] = []
    for item in (raw or "").split(","):
        value = item.strip()
        if not value:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        values.append(value)
    return values


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    app_env: str = "dev"
    app_log_level: str = "INFO"
    app_log_stdout: bool = True
    app_log_file: str | None = "logs/pm_path_arb.log"
    app_error_log_file: str | None = "logs/pm_path_arb.error.log"
    app_log_max_bytes: int = 10_485_760
    app_log_backup_count: int = 10

    polymarket_chain_id: int = 137
    polymarket_gamma_host: str = "https://gamma-api.polymarket.com"
    polymarket_clob_host: str = "https://clob.polymarket.com"
    polymarket_data_api_host: str = "https://data-api.polymarket.com"
    polymarket_signature_type: SignatureType = SignatureType.PROXY_WALLET

    polymarket_signer_private_key: SecretStr | None = None
    polymarket_signer_address: str | None = None
    polymarket_funder_address: str | None = None

    polymarket_api_key: str | None = None
    polymarket_api_secret: SecretStr | None = None
    polymarket_api_passphrase: SecretStr | None = None
    polymarket_api_credentials_json: str | None = None

    polymarket_target_cities: str | None = None
    polymarket_local_order_time: str = "02:00"
    polymarket_shares_per_bucket: str = "10"
    polymarket_order_check_interval_minutes: int = 10
    polymarket_redeem_check_interval_minutes: int = 30

    polymarket_live_kill_switch: bool = False
    polymarket_live_kill_switch_file: str | None = None
    polymarket_live_action: str = "preflight"
    polymarket_live_output_json: str | None = None
    polymarket_live_nonce: int | None = None
    polymarket_live_order_id: str | None = None
    polymarket_live_market_id: str | None = None
    polymarket_live_asset_id: str | None = None
    polymarket_live_trade_id: str | None = None
    polymarket_live_maker_address: str | None = None
    polymarket_live_include_closed_positions: bool = False
    polymarket_live_include_activity: bool = False
    polymarket_live_activity_type: str | None = None
    polymarket_live_portfolio_limit: int = 100
    polymarket_live_portfolio_offset: int = 0
    polymarket_live_conditional_allowance_token_ids: str | None = None
    polymarket_live_update_conditional_allowance_token_ids: str | None = None
    polymarket_live_order_json: str | None = None
    polymarket_live_cancel_order_id: str | None = None
    polymarket_live_condition_id: str | None = None
    polymarket_live_index_sets: str | None = None
    polymarket_live_partition: str | None = None
    polymarket_live_amount_raw: int | None = None
    polymarket_live_outcome: str | None = None
    polymarket_live_market_query_limit: int = 100

    polymarket_automation_enabled: bool = False
    polymarket_automation_mode: str = "dry_run"
    polymarket_automation_cycle_jitter_seconds: int = 5
    polymarket_automation_max_cycles: int | None = None
    polymarket_automation_report_json: str | None = None
    polymarket_automation_heartbeat_json: str | None = None
    polymarket_automation_failure_backoff_seconds: int = 30
    polymarket_automation_failure_backoff_max_seconds: int = 300
    polymarket_automation_max_consecutive_failures: int = 5
    polymarket_automation_auto_redeem_enabled: bool = True
    polymarket_automation_redeem_max_retries: int = 10
    polymarket_automation_redeem_backoff_seconds: int = 60
    polymarket_automation_redemption_ledger_json: str = ".runtime/redemption_ledger.json"

    polymarket_market_page_size: int = 200
    polymarket_market_max_pages: int = 5
    polymarket_max_reprices_per_run: int = 3
    polymarket_reprice_drift_ticks: int = 3
    polymarket_tick_improvement: int = 1
    polymarket_order_type: str = "GTC"
    polymarket_use_available_balance: bool = True
    polymarket_min_available_balance_to_scan_usd: str = "20"
    polymarket_min_cash_buffer_usd: str = "25"
    polymarket_portfolio_limit: int = 100
    polymarket_portfolio_offset: int = 0
    polymarket_daemon_poll_interval_seconds: int = 60
    polymarket_city_resolution_cache_json: str = ".runtime/city_resolution_cache.json"
    polymarket_city_schedule_state_json: str = ".runtime/city_schedule_state.json"

    polymarket_relayer_host: str = "https://relayer-v2.polymarket.com"
    polymarket_builder_code: str | None = None
    polymarket_builder_api_key: str | None = None
    polymarket_builder_secret: SecretStr | None = None
    polymarket_builder_passphrase: SecretStr | None = None
    polymarket_tomorrow_api_key: SecretStr | None = None
    polymarket_openweather_api_key: SecretStr | None = None
    polymarket_accuweather_api_key: SecretStr | None = None
    polymarket_noaa_cdo_api_token: SecretStr | None = None
    polymarket_user_watch_address: str | None = None
    polymarket_user_watch_poll_interval_seconds: float = 1.5
    polymarket_user_watch_trades_limit: int = 50
    polymarket_user_watch_state_json: str = ".runtime/polymarket_user_trade_watch_state.json"

    polymarket_temperature_target_cities: str | None = None
    polymarket_temperature_blacklist_cities: str | None = None
    polymarket_temperature_global_top_k_buckets: int = 20
    polymarket_temperature_max_days_ahead: int = 0
    polymarket_temperature_local_start_time: str = "07:00"
    polymarket_temperature_city_entry_hour_map_json: str | None = None
    polymarket_temperature_breakout_poll_seconds: int = 300
    polymarket_temperature_breakout_universe_refresh_seconds: int = 60
    polymarket_temperature_t1_seconds: int = 180
    polymarket_temperature_max_quote_age_seconds: int = 900
    polymarket_temperature_buy_yes: bool = True
    polymarket_temperature_buy_no: bool = False
    polymarket_temperature_breakout_enabled: bool = True
    polymarket_temperature_pullback_enabled: bool = True
    polymarket_temperature_buy_no_min_entry_price: Decimal = Decimal("0.60")
    polymarket_temperature_buy_no_max_entry_price: Decimal = Decimal("0.95")
    polymarket_temperature_breakout_buy_no_max_entry_price: Decimal = Decimal("0.95")
    polymarket_temperature_order_shares: Decimal | None = None
    polymarket_temperature_breakout_order_shares: Decimal | None = None
    polymarket_temperature_pullback_order_shares: Decimal | None = None
    polymarket_temperature_city_high_accuracy_cities: str | None = None
    polymarket_temperature_city_high_accuracy_multiplier: Decimal = Decimal("1.0")
    polymarket_temperature_city_conservative_cities: str | None = None
    polymarket_temperature_city_conservative_multiplier: Decimal = Decimal("1.0")
    polymarket_temperature_city_hot_bias_cities: str | None = None
    polymarket_temperature_city_cold_bias_cities: str | None = None
    polymarket_temperature_ordinary_price_band_le_090_multiplier: Decimal = Decimal("1.25")
    polymarket_temperature_ordinary_price_band_le_093_multiplier: Decimal = Decimal("1.00")
    polymarket_temperature_ordinary_price_band_le_095_multiplier: Decimal = Decimal("0.75")
    polymarket_temperature_ordinary_price_band_le_096_multiplier: Decimal = Decimal("0.50")
    polymarket_temperature_forecast_providers: str = "open_meteo,noaa_gfs,icon"
    polymarket_temperature_forecast_min_quorum: int = 3
    polymarket_temperature_forecast_soft_staleness_minutes: int = 90
    polymarket_temperature_forecast_max_staleness_minutes: int = 180
    polymarket_temperature_forecast_max_disagreement_c: Decimal = Decimal("2.5")
    polymarket_temperature_supplementary_observation_sources: str | None = "aviationweather"
    polymarket_temperature_supplementary_observation_timeout_seconds: float = 3.0
    polymarket_temperature_supplementary_observation_alert_delta_c: Decimal = Decimal("2.0")
    polymarket_temperature_same_day_observation_guard_local_time: str = "11:00"
    polymarket_temperature_same_day_observation_max_age_minutes: int = 90
    polymarket_temperature_same_day_observation_min_points_after_guard: int = 2
    polymarket_temperature_observed_bucket_stop_loss_start_local_time: str = "11:00"
    polymarket_temperature_observed_bucket_stop_loss_confirmation_minutes: int = 60
    polymarket_temperature_observed_bucket_stop_loss_fallback_local_time: str = "15:00"
    polymarket_temperature_entry_ev_threshold: Decimal = Decimal("0.04")
    polymarket_temperature_exit_ev_threshold: Decimal = Decimal("0.02")
    polymarket_temperature_fill_penalty: Decimal = Decimal("0.01")
    polymarket_temperature_stale_data_penalty: Decimal = Decimal("0.02")
    polymarket_temperature_maker_tick_improvement: int = 1
    polymarket_temperature_entry_buffer_ticks: int = 0
    polymarket_temperature_exit_buffer_ticks: int = 1
    polymarket_temperature_max_reprices_per_order: int = 3
    polymarket_temperature_reprice_step_ticks: int = 1
    polymarket_temperature_min_quote_lifetime_seconds: int = 90
    polymarket_temperature_min_lifecycle_t1_cycles: int = 3
    polymarket_temperature_max_unfilled_churn_per_event: int = 8
    polymarket_temperature_max_order_notional_usd: Decimal = Decimal("20")
    polymarket_temperature_max_bucket_notional_usd: Decimal = Decimal("40")
    polymarket_temperature_max_event_notional_usd: Decimal = Decimal("60")
    polymarket_temperature_max_city_day_notional_usd: Decimal = Decimal("60")
    polymarket_temperature_max_global_notional_usd: Decimal = Decimal("120")
    polymarket_temperature_max_buckets_per_event: int = 2
    polymarket_temperature_daily_loss_limit_usd: Decimal = Decimal("30")
    polymarket_temperature_max_position_age_t1_cycles: int = 8
    polymarket_temperature_max_consecutive_execution_failures: int = 3
    polymarket_temperature_mode: str = "paper"
    polymarket_temperature_session_step_count: int = 3
    polymarket_temperature_decision_log_jsonl: str | None = None
    polymarket_temperature_observation_audit_jsonl: str | None = None
    polymarket_temperature_snapshot_dir: str | None = None
    polymarket_temperature_replay_dataset_dir: str | None = None
    polymarket_temperature_calibration_table_json: str | None = None
    polymarket_temperature_alpha_enabled: bool = False
    polymarket_temperature_alpha_manifest_json: str | None = None
    polymarket_temperature_alpha_min_feature_coverage: Decimal = Decimal("0.80")
    polymarket_temperature_alpha_min_confidence_score: Decimal = Decimal("0.35")
    polymarket_temperature_alpha_force_baseline_only: bool = False
    polymarket_temperature_kill_switch_file: str | None = None
    polymarket_telegram_enabled: bool = False
    polymarket_telegram_bot_token: SecretStr | None = None
    polymarket_telegram_chat_id: str | None = None
    polymarket_telegram_api_host: str = "https://api.telegram.org"
    polymarket_telegram_font_path: str | None = None

    @property
    def polymarket_live_kill_switch_path(self) -> Path | None:
        if not self.polymarket_live_kill_switch_file:
            return None
        return Path(self.polymarket_live_kill_switch_file)

    @property
    def polymarket_target_city_names(self) -> list[str]:
        return _parse_csv_values(self.polymarket_target_cities)

    @property
    def polymarket_local_order_time_value(self) -> time:
        match = _ORDER_TIME_PATTERN.match(self.polymarket_local_order_time)
        if match is None:
            raise ConfigurationError("POLYMARKET_LOCAL_ORDER_TIME must use HH or HH:MM format")
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour > 23 or minute > 59:
            raise ConfigurationError("POLYMARKET_LOCAL_ORDER_TIME must be a valid local time")
        return time(hour=hour, minute=minute)

    @property
    def polymarket_temperature_target_city_names(self) -> list[str]:
        return _parse_csv_values(self.polymarket_temperature_target_cities)

    @property
    def polymarket_temperature_blacklist_city_names(self) -> list[str]:
        return _parse_csv_values(self.polymarket_temperature_blacklist_cities)

    @property
    def polymarket_temperature_local_start_time_value(self) -> time:
        match = _ORDER_TIME_PATTERN.match(self.polymarket_temperature_local_start_time)
        if match is None:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_LOCAL_START_TIME must use HH or HH:MM format"
            )
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour > 23 or minute > 59:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_LOCAL_START_TIME must be a valid local time"
            )
        return time(hour=hour, minute=minute)

    @property
    def polymarket_temperature_city_entry_hour_map(self) -> dict[str, time]:
        if not self.polymarket_temperature_city_entry_hour_map_json:
            return {}
        try:
            payload = json.loads(self.polymarket_temperature_city_entry_hour_map_json)
        except json.JSONDecodeError as exc:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_CITY_ENTRY_HOUR_MAP_JSON must be valid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_CITY_ENTRY_HOUR_MAP_JSON must decode to an object"
            )
        parsed: dict[str, time] = {}
        for raw_key, raw_value in payload.items():
            key = canonical_city_policy_key(str(raw_key))
            if not key:
                raise ConfigurationError(
                    "POLYMARKET_TEMPERATURE_CITY_ENTRY_HOUR_MAP_JSON contains an empty city key"
                )
            match = _ORDER_TIME_PATTERN.match(str(raw_value))
            if match is None:
                raise ConfigurationError(
                    "POLYMARKET_TEMPERATURE_CITY_ENTRY_HOUR_MAP_JSON values must use HH or HH:MM format"
                )
            hour = int(match.group(1))
            minute = int(match.group(2) or 0)
            if hour > 23 or minute > 59:
                raise ConfigurationError(
                    "POLYMARKET_TEMPERATURE_CITY_ENTRY_HOUR_MAP_JSON values must be valid local times"
                )
            parsed[key] = time(hour=hour, minute=minute)
        return parsed

    @property
    def polymarket_temperature_observed_bucket_stop_loss_fallback_local_time_value(
        self,
    ) -> time:
        match = _ORDER_TIME_PATTERN.match(
            self.polymarket_temperature_observed_bucket_stop_loss_fallback_local_time
        )
        if match is None:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_FALLBACK_LOCAL_TIME "
                "must use HH or HH:MM format"
            )
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour > 23 or minute > 59:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_FALLBACK_LOCAL_TIME "
                "must be a valid local time"
            )
        return time(hour=hour, minute=minute)

    @property
    def polymarket_temperature_city_high_accuracy_city_keys(self) -> list[str]:
        parsed = canonical_city_policy_keys(
            _parse_csv_values(self.polymarket_temperature_city_high_accuracy_cities)
        )
        return list(parsed or default_high_accuracy_city_keys())

    @property
    def polymarket_temperature_city_conservative_city_keys(self) -> list[str]:
        parsed = canonical_city_policy_keys(
            _parse_csv_values(self.polymarket_temperature_city_conservative_cities)
        )
        return list(parsed or default_conservative_city_keys())

    @property
    def polymarket_temperature_city_hot_bias_city_keys(self) -> list[str]:
        return list(
            canonical_city_policy_keys(
                _parse_csv_values(self.polymarket_temperature_city_hot_bias_cities)
            )
        )

    @property
    def polymarket_temperature_city_cold_bias_city_keys(self) -> list[str]:
        return list(
            canonical_city_policy_keys(
                _parse_csv_values(self.polymarket_temperature_city_cold_bias_cities)
            )
        )

    @property
    def polymarket_temperature_forecast_provider_ids(self) -> list[str]:
        return _parse_csv_values(self.polymarket_temperature_forecast_providers)

    @property
    def polymarket_temperature_supplementary_observation_source_ids(self) -> list[str]:
        return _parse_csv_values(self.polymarket_temperature_supplementary_observation_sources)

    @property
    def polymarket_temperature_same_day_observation_guard_local_time_value(self) -> time:
        match = _ORDER_TIME_PATTERN.match(
            self.polymarket_temperature_same_day_observation_guard_local_time
        )
        if match is None:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_SAME_DAY_OBSERVATION_GUARD_LOCAL_TIME "
                "must use HH or HH:MM format"
            )
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour > 23 or minute > 59:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_SAME_DAY_OBSERVATION_GUARD_LOCAL_TIME "
                "must be a valid local time"
            )
        return time(hour=hour, minute=minute)

    @property
    def polymarket_temperature_decision_log_path(self) -> Path | None:
        if not self.polymarket_temperature_decision_log_jsonl:
            return None
        return Path(self.polymarket_temperature_decision_log_jsonl)

    @property
    def polymarket_temperature_observation_audit_path(self) -> Path | None:
        if not self.polymarket_temperature_observation_audit_jsonl:
            return None
        return Path(self.polymarket_temperature_observation_audit_jsonl)

    @property
    def polymarket_temperature_observed_bucket_stop_loss_start_local_time_value(self) -> time:
        match = _ORDER_TIME_PATTERN.match(
            self.polymarket_temperature_observed_bucket_stop_loss_start_local_time
        )
        if match is None:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_START_LOCAL_TIME "
                "must use HH or HH:MM format"
            )
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour > 23 or minute > 59:
            raise ConfigurationError(
                "POLYMARKET_TEMPERATURE_OBSERVED_BUCKET_STOP_LOSS_START_LOCAL_TIME "
                "must be a valid local time"
            )
        return time(hour=hour, minute=minute)

    @property
    def polymarket_temperature_snapshot_path(self) -> Path | None:
        if not self.polymarket_temperature_snapshot_dir:
            return None
        return Path(self.polymarket_temperature_snapshot_dir)

    @property
    def polymarket_temperature_replay_dataset_path(self) -> Path | None:
        if not self.polymarket_temperature_replay_dataset_dir:
            return None
        return Path(self.polymarket_temperature_replay_dataset_dir)

    @property
    def polymarket_temperature_calibration_table_path(self) -> Path | None:
        if not self.polymarket_temperature_calibration_table_json:
            return None
        return Path(self.polymarket_temperature_calibration_table_json)

    @property
    def polymarket_temperature_alpha_manifest_path(self) -> Path | None:
        if not self.polymarket_temperature_alpha_manifest_json:
            return None
        return Path(self.polymarket_temperature_alpha_manifest_json)

    @property
    def polymarket_temperature_kill_switch_path(self) -> Path | None:
        if not self.polymarket_temperature_kill_switch_file:
            return None
        return Path(self.polymarket_temperature_kill_switch_file)

    @property
    def polymarket_user_watch_state_path(self) -> Path | None:
        if not self.polymarket_user_watch_state_json:
            return None
        return Path(self.polymarket_user_watch_state_json)
