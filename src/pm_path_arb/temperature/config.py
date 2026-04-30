from __future__ import annotations

from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pm_path_arb.common.city_policy import canonical_city_policy_keys
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.temperature.types import TemperatureRuntimeMode

SUPPORTED_PRIMARY_PROVIDERS = {
    "open_meteo",
    "noaa_gfs",
    "ecmwf",
    "icon",
    "tomorrow_io",
    "openweather",
    "accuweather",
}

SUPPORTED_REFERENCE_PROVIDERS = {
    "tropical_tidbits",
    "windy",
    "climate_reanalyzer",
    "noaa_cdo",
}


class TemperatureBaseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TemperatureUniverseConfig(TemperatureBaseConfig):
    target_cities: list[str] = Field(default_factory=list)
    blacklist_cities: list[str] = Field(default_factory=list)
    global_top_k_buckets: int = 20
    max_days_ahead: int = 0
    local_start_time: time = time(hour=7)
    city_entry_hour_map: dict[str, time] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_target_cities(self) -> Self:
        if self.global_top_k_buckets < 1:
            raise ConfigurationError("temperature strategy requires global_top_k_buckets >= 1")
        if self.max_days_ahead < 0:
            raise ConfigurationError("temperature strategy requires max_days_ahead >= 0")
        return self


class TemperatureForecastConfig(TemperatureBaseConfig):
    providers: list[str] = Field(default_factory=list)
    min_quorum: int = 3
    soft_staleness_minutes: int = 90
    max_staleness_minutes: int = 180
    max_disagreement_c: Decimal = Decimal("2.5")
    supplementary_observation_sources: list[str] = Field(default_factory=list)
    supplementary_observation_timeout_seconds: float = 3.0
    supplementary_observation_alert_delta_c: Decimal = Decimal("2.0")
    same_day_observation_guard_local_time: time = time(hour=11)
    same_day_observation_max_age_minutes: int = 90
    same_day_observation_min_points_after_guard: int = 2
    calibration_table_json: Path | None = None

    @model_validator(mode="after")
    def validate_forecast(self) -> Self:
        supported = SUPPORTED_PRIMARY_PROVIDERS | SUPPORTED_REFERENCE_PROVIDERS
        unknown = [provider for provider in self.providers if provider not in supported]
        if unknown:
            raise ConfigurationError(f"unsupported forecast providers: {unknown}")
        enabled_primary_count = sum(
            1 for provider in self.providers if provider in SUPPORTED_PRIMARY_PROVIDERS
        )
        if self.min_quorum < 1:
            raise ConfigurationError("forecast min_quorum must be >= 1")
        if self.min_quorum > enabled_primary_count:
            raise ConfigurationError(
                "forecast min_quorum cannot exceed enabled primary provider count"
            )
        if self.soft_staleness_minutes >= self.max_staleness_minutes:
            raise ConfigurationError("soft staleness must be lower than hard staleness")
        unsupported_supplementary_sources = [
            source
            for source in self.supplementary_observation_sources
            if source != "aviationweather"
        ]
        if unsupported_supplementary_sources:
            raise ConfigurationError(
                "unsupported supplementary observation sources: "
                f"{unsupported_supplementary_sources}"
            )
        if self.supplementary_observation_timeout_seconds <= 0:
            raise ConfigurationError(
                "supplementary_observation_timeout_seconds must be positive"
            )
        if self.supplementary_observation_alert_delta_c <= 0:
            raise ConfigurationError(
                "supplementary_observation_alert_delta_c must be positive"
            )
        if self.same_day_observation_max_age_minutes < 1:
            raise ConfigurationError(
                "same_day_observation_max_age_minutes must be >= 1"
            )
        if self.same_day_observation_min_points_after_guard < 1:
            raise ConfigurationError(
                "same_day_observation_min_points_after_guard must be >= 1"
            )
        return self


class TemperaturePricingConfig(TemperatureBaseConfig):
    entry_ev_threshold: Decimal = Decimal("0.04")
    exit_ev_threshold: Decimal = Decimal("0.02")
    fill_penalty: Decimal = Decimal("0.01")
    stale_data_penalty: Decimal = Decimal("0.02")


class TemperatureAlphaConfig(TemperatureBaseConfig):
    enabled: bool = False
    manifest_json: Path | None = None
    min_feature_coverage: Decimal = Decimal("0.80")
    min_confidence_score: Decimal = Decimal("0.35")
    force_baseline_only: bool = False

    @model_validator(mode="after")
    def validate_alpha(self) -> Self:
        for field_name in ("min_feature_coverage", "min_confidence_score"):
            value = getattr(self, field_name)
            if not Decimal("0") <= value <= Decimal("1"):
                raise ConfigurationError(f"{field_name} must be in [0, 1]")
        return self


class TemperatureExecutionConfig(TemperatureBaseConfig):
    t1_seconds: int = 180
    max_quote_age_seconds: int = 900
    observed_bucket_stop_loss_start_local_time: time = time(hour=11)
    observed_bucket_stop_loss_confirmation_minutes: int = 60
    observed_bucket_stop_loss_fallback_local_time: time = time(hour=15)
    buy_yes: bool = True
    buy_no: bool = False
    breakout_enabled: bool = True
    pullback_enabled: bool = True
    buy_no_min_entry_price: Decimal = Decimal("0.01")
    buy_no_max_entry_price: Decimal = Decimal("0.95")
    breakout_buy_no_max_entry_price: Decimal = Decimal("0.95")
    maker_tick_improvement: int = 1
    entry_buffer_ticks: int = 0
    exit_buffer_ticks: int = 1
    max_reprices_per_order: int = 3
    reprice_step_ticks: int = 1
    min_quote_lifetime_seconds: int = 90
    min_lifecycle_t1_cycles: int = 3
    max_unfilled_churn_per_event: int = 8

    @model_validator(mode="after")
    def validate_execution(self) -> Self:
        if self.t1_seconds < 1:
            raise ConfigurationError("t1_seconds must be >= 1")
        if self.max_quote_age_seconds <= self.t1_seconds:
            raise ConfigurationError("max_quote_age_seconds must be greater than t1_seconds")
        if self.min_quote_lifetime_seconds > self.t1_seconds:
            raise ConfigurationError("min_quote_lifetime_seconds must be <= t1_seconds")
        if self.observed_bucket_stop_loss_confirmation_minutes < 0:
            raise ConfigurationError(
                "observed_bucket_stop_loss_confirmation_minutes must be >= 0"
            )
        if not Decimal("0") < self.buy_no_min_entry_price < Decimal("1"):
            raise ConfigurationError("buy_no_min_entry_price must be between 0 and 1")
        if not Decimal("0") < self.buy_no_max_entry_price < Decimal("1"):
            raise ConfigurationError("buy_no_max_entry_price must be between 0 and 1")
        if not Decimal("0") < self.breakout_buy_no_max_entry_price < Decimal("1"):
            raise ConfigurationError("breakout_buy_no_max_entry_price must be between 0 and 1")
        if self.buy_no_min_entry_price > self.buy_no_max_entry_price:
            raise ConfigurationError(
                "buy_no_min_entry_price must be less than or equal to buy_no_max_entry_price"
            )
        return self


class TemperatureRiskConfig(TemperatureBaseConfig):
    order_shares: Decimal | None = None
    breakout_order_shares: Decimal | None = None
    pullback_order_shares: Decimal | None = None
    city_high_accuracy_cities: list[str] = Field(default_factory=list)
    city_high_accuracy_multiplier: Decimal = Decimal("1.0")
    city_conservative_cities: list[str] = Field(default_factory=list)
    city_conservative_multiplier: Decimal = Decimal("1.0")
    city_hot_bias_cities: list[str] = Field(default_factory=list)
    city_cold_bias_cities: list[str] = Field(default_factory=list)
    ordinary_price_band_le_090_multiplier: Decimal = Decimal("1.25")
    ordinary_price_band_le_093_multiplier: Decimal = Decimal("1.00")
    ordinary_price_band_le_095_multiplier: Decimal = Decimal("0.75")
    ordinary_price_band_le_096_multiplier: Decimal = Decimal("0.50")
    max_order_notional_usd: Decimal = Decimal("20")
    max_bucket_notional_usd: Decimal = Decimal("40")
    max_event_notional_usd: Decimal = Decimal("60")
    max_city_day_notional_usd: Decimal = Decimal("60")
    max_global_notional_usd: Decimal = Decimal("120")
    max_buckets_per_event: int = 2
    daily_loss_limit_usd: Decimal = Decimal("30")
    max_position_age_t1_cycles: int = 8
    max_consecutive_execution_failures: int = 3

    @model_validator(mode="after")
    def validate_caps(self) -> Self:
        for field_name in (
            "order_shares",
            "breakout_order_shares",
            "pullback_order_shares",
            "city_high_accuracy_multiplier",
            "city_conservative_multiplier",
        ):
            value = getattr(self, field_name)
            if value is not None and value <= 0:
                raise ConfigurationError(f"{field_name} must be > 0 when configured")
        for field_name in (
            "ordinary_price_band_le_090_multiplier",
            "ordinary_price_band_le_093_multiplier",
            "ordinary_price_band_le_095_multiplier",
            "ordinary_price_band_le_096_multiplier",
        ):
            value = getattr(self, field_name)
            if value is not None and value < 0:
                raise ConfigurationError(f"{field_name} must be >= 0 when configured")
        overlapping_directional_cities = sorted(
            set(canonical_city_policy_keys(self.city_hot_bias_cities))
            & set(canonical_city_policy_keys(self.city_cold_bias_cities))
        )
        if overlapping_directional_cities:
            raise ConfigurationError(
                "city_hot_bias_cities and city_cold_bias_cities must not overlap: "
                f"{', '.join(overlapping_directional_cities)}"
            )
        return self


class TemperatureRuntimeConfig(TemperatureBaseConfig):
    mode: TemperatureRuntimeMode = TemperatureRuntimeMode.PAPER
    decision_log_jsonl: Path | None = None
    observation_audit_jsonl: Path | None = None
    snapshot_dir: Path | None = None
    replay_dataset_dir: Path | None = None
    kill_switch_file: Path | None = None


class TemperatureStrategyConfig(TemperatureBaseConfig):
    universe: TemperatureUniverseConfig
    forecast: TemperatureForecastConfig
    alpha: TemperatureAlphaConfig = Field(default_factory=TemperatureAlphaConfig)
    pricing: TemperaturePricingConfig
    execution: TemperatureExecutionConfig
    risk: TemperatureRiskConfig
    runtime: TemperatureRuntimeConfig


def load_temperature_strategy_config(
    *, env_settings: EnvSettings | None = None
) -> TemperatureStrategyConfig:
    settings = env_settings or EnvSettings()

    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(
            target_cities=settings.polymarket_temperature_target_city_names,
            blacklist_cities=settings.polymarket_temperature_blacklist_city_names,
            global_top_k_buckets=settings.polymarket_temperature_global_top_k_buckets,
            max_days_ahead=settings.polymarket_temperature_max_days_ahead,
            local_start_time=settings.polymarket_temperature_local_start_time_value,
            city_entry_hour_map=settings.polymarket_temperature_city_entry_hour_map,
        ),
        forecast=TemperatureForecastConfig(
            providers=settings.polymarket_temperature_forecast_provider_ids,
            min_quorum=settings.polymarket_temperature_forecast_min_quorum,
            soft_staleness_minutes=settings.polymarket_temperature_forecast_soft_staleness_minutes,
            max_staleness_minutes=settings.polymarket_temperature_forecast_max_staleness_minutes,
            max_disagreement_c=settings.polymarket_temperature_forecast_max_disagreement_c,
            supplementary_observation_sources=(
                settings.polymarket_temperature_supplementary_observation_source_ids
            ),
            supplementary_observation_timeout_seconds=(
                settings.polymarket_temperature_supplementary_observation_timeout_seconds
            ),
            supplementary_observation_alert_delta_c=(
                settings.polymarket_temperature_supplementary_observation_alert_delta_c
            ),
            same_day_observation_guard_local_time=(
                settings.polymarket_temperature_same_day_observation_guard_local_time_value
            ),
            same_day_observation_max_age_minutes=(
                settings.polymarket_temperature_same_day_observation_max_age_minutes
            ),
            same_day_observation_min_points_after_guard=(
                settings.polymarket_temperature_same_day_observation_min_points_after_guard
            ),
            calibration_table_json=settings.polymarket_temperature_calibration_table_path,
        ),
        alpha=TemperatureAlphaConfig(
            enabled=settings.polymarket_temperature_alpha_enabled,
            manifest_json=settings.polymarket_temperature_alpha_manifest_path,
            min_feature_coverage=settings.polymarket_temperature_alpha_min_feature_coverage,
            min_confidence_score=settings.polymarket_temperature_alpha_min_confidence_score,
            force_baseline_only=settings.polymarket_temperature_alpha_force_baseline_only,
        ),
        pricing=TemperaturePricingConfig(
            entry_ev_threshold=settings.polymarket_temperature_entry_ev_threshold,
            exit_ev_threshold=settings.polymarket_temperature_exit_ev_threshold,
            fill_penalty=settings.polymarket_temperature_fill_penalty,
            stale_data_penalty=settings.polymarket_temperature_stale_data_penalty,
        ),
        execution=TemperatureExecutionConfig(
            t1_seconds=settings.polymarket_temperature_t1_seconds,
            max_quote_age_seconds=settings.polymarket_temperature_max_quote_age_seconds,
            observed_bucket_stop_loss_start_local_time=(
                settings.polymarket_temperature_observed_bucket_stop_loss_start_local_time_value
            ),
            observed_bucket_stop_loss_confirmation_minutes=(
                settings.polymarket_temperature_observed_bucket_stop_loss_confirmation_minutes
            ),
            observed_bucket_stop_loss_fallback_local_time=(
                settings.polymarket_temperature_observed_bucket_stop_loss_fallback_local_time_value
            ),
            buy_yes=settings.polymarket_temperature_buy_yes,
            buy_no=settings.polymarket_temperature_buy_no,
            breakout_enabled=settings.polymarket_temperature_breakout_enabled,
            pullback_enabled=settings.polymarket_temperature_pullback_enabled,
            buy_no_min_entry_price=settings.polymarket_temperature_buy_no_min_entry_price,
            buy_no_max_entry_price=settings.polymarket_temperature_buy_no_max_entry_price,
            breakout_buy_no_max_entry_price=(
                settings.polymarket_temperature_breakout_buy_no_max_entry_price
            ),
            maker_tick_improvement=settings.polymarket_temperature_maker_tick_improvement,
            entry_buffer_ticks=settings.polymarket_temperature_entry_buffer_ticks,
            exit_buffer_ticks=settings.polymarket_temperature_exit_buffer_ticks,
            max_reprices_per_order=settings.polymarket_temperature_max_reprices_per_order,
            reprice_step_ticks=settings.polymarket_temperature_reprice_step_ticks,
            min_quote_lifetime_seconds=settings.polymarket_temperature_min_quote_lifetime_seconds,
            min_lifecycle_t1_cycles=settings.polymarket_temperature_min_lifecycle_t1_cycles,
            max_unfilled_churn_per_event=settings.polymarket_temperature_max_unfilled_churn_per_event,
        ),
        risk=TemperatureRiskConfig(
            order_shares=settings.polymarket_temperature_order_shares,
            breakout_order_shares=settings.polymarket_temperature_breakout_order_shares,
            pullback_order_shares=settings.polymarket_temperature_pullback_order_shares,
            city_high_accuracy_cities=(
                settings.polymarket_temperature_city_high_accuracy_city_keys
            ),
            city_high_accuracy_multiplier=(
                settings.polymarket_temperature_city_high_accuracy_multiplier
            ),
            city_conservative_cities=(
                settings.polymarket_temperature_city_conservative_city_keys
            ),
            city_conservative_multiplier=(
                settings.polymarket_temperature_city_conservative_multiplier
            ),
            city_hot_bias_cities=(
                settings.polymarket_temperature_city_hot_bias_city_keys
            ),
            city_cold_bias_cities=(
                settings.polymarket_temperature_city_cold_bias_city_keys
            ),
            ordinary_price_band_le_090_multiplier=(
                settings.polymarket_temperature_ordinary_price_band_le_090_multiplier
            ),
            ordinary_price_band_le_093_multiplier=(
                settings.polymarket_temperature_ordinary_price_band_le_093_multiplier
            ),
            ordinary_price_band_le_095_multiplier=(
                settings.polymarket_temperature_ordinary_price_band_le_095_multiplier
            ),
            ordinary_price_band_le_096_multiplier=(
                settings.polymarket_temperature_ordinary_price_band_le_096_multiplier
            ),
            max_order_notional_usd=settings.polymarket_temperature_max_order_notional_usd,
            max_bucket_notional_usd=settings.polymarket_temperature_max_bucket_notional_usd,
            max_event_notional_usd=settings.polymarket_temperature_max_event_notional_usd,
            max_city_day_notional_usd=settings.polymarket_temperature_max_city_day_notional_usd,
            max_global_notional_usd=settings.polymarket_temperature_max_global_notional_usd,
            max_buckets_per_event=settings.polymarket_temperature_max_buckets_per_event,
            daily_loss_limit_usd=settings.polymarket_temperature_daily_loss_limit_usd,
            max_position_age_t1_cycles=settings.polymarket_temperature_max_position_age_t1_cycles,
            max_consecutive_execution_failures=(
                settings.polymarket_temperature_max_consecutive_execution_failures
            ),
        ),
        runtime=TemperatureRuntimeConfig(
            mode=TemperatureRuntimeMode(settings.polymarket_temperature_mode),
            decision_log_jsonl=settings.polymarket_temperature_decision_log_path,
            observation_audit_jsonl=settings.polymarket_temperature_observation_audit_path,
            snapshot_dir=settings.polymarket_temperature_snapshot_path,
            replay_dataset_dir=settings.polymarket_temperature_replay_dataset_path,
            kill_switch_file=settings.polymarket_temperature_kill_switch_path,
        ),
    )
