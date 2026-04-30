from datetime import time
from decimal import Decimal

import pytest

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.temperature.config import load_temperature_strategy_config
from pm_path_arb.temperature.types import TemperatureRuntimeMode


def test_load_temperature_strategy_config_uses_phase_one_defaults() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai, London, Shanghai",
        polymarket_temperature_global_top_k_buckets=20,
        polymarket_temperature_max_days_ahead=0,
        polymarket_temperature_local_start_time="07:00",
        polymarket_temperature_city_entry_hour_map_json='{"Toronto":"01:00","NYC":"02:00"}',
        polymarket_temperature_forecast_providers="open_meteo,noaa_gfs,icon",
        polymarket_temperature_forecast_min_quorum=3,
        polymarket_temperature_same_day_observation_max_age_minutes=90,
        polymarket_temperature_same_day_observation_min_points_after_guard=2,
        polymarket_temperature_observed_bucket_stop_loss_start_local_time="11:00",
        polymarket_temperature_observed_bucket_stop_loss_confirmation_minutes=75,
        polymarket_temperature_observed_bucket_stop_loss_fallback_local_time="15:30",
        polymarket_temperature_alpha_enabled=False,
        polymarket_temperature_alpha_min_feature_coverage=Decimal("0.80"),
        polymarket_temperature_entry_ev_threshold=Decimal("0.04"),
        polymarket_temperature_t1_seconds=180,
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_buy_no=False,
        polymarket_temperature_buy_no_min_entry_price=Decimal("0.60"),
        polymarket_temperature_breakout_buy_no_max_entry_price=Decimal("0.95"),
        polymarket_temperature_city_high_accuracy_cities="London,Seattle",
        polymarket_temperature_city_high_accuracy_multiplier=Decimal("1.10"),
        polymarket_temperature_city_conservative_cities="Houston,Jakarta",
        polymarket_temperature_city_conservative_multiplier=Decimal("0.90"),
        polymarket_temperature_city_hot_bias_cities="Tokyo,Busan",
        polymarket_temperature_city_cold_bias_cities="San Francisco,NYC",
        polymarket_temperature_ordinary_price_band_le_090_multiplier=Decimal("1.30"),
        polymarket_temperature_ordinary_price_band_le_093_multiplier=Decimal("1.05"),
        polymarket_temperature_ordinary_price_band_le_095_multiplier=Decimal("0.80"),
        polymarket_temperature_ordinary_price_band_le_096_multiplier=Decimal("0.55"),
        polymarket_temperature_max_global_notional_usd=Decimal("120"),
        polymarket_temperature_observation_audit_jsonl="",
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.universe.target_cities == ["Shanghai", "London"]
    assert config.universe.global_top_k_buckets == 20
    assert config.universe.max_days_ahead == 0
    assert config.universe.local_start_time == time(hour=7)
    assert config.universe.city_entry_hour_map == {
        "toronto": time(hour=1),
        "new york": time(hour=2),
    }
    assert config.forecast.providers == ["open_meteo", "noaa_gfs", "icon"]
    assert config.forecast.min_quorum == 3
    assert config.forecast.supplementary_observation_sources == ["aviationweather"]
    assert config.forecast.supplementary_observation_timeout_seconds == 3.0
    assert config.forecast.supplementary_observation_alert_delta_c == Decimal("2.0")
    assert config.forecast.same_day_observation_guard_local_time == time(hour=11)
    assert config.forecast.same_day_observation_max_age_minutes == 90
    assert config.forecast.same_day_observation_min_points_after_guard == 2
    assert config.alpha.enabled is False
    assert config.alpha.min_feature_coverage == Decimal("0.80")
    assert config.pricing.entry_ev_threshold == Decimal("0.04")
    assert config.execution.t1_seconds == 180
    assert config.execution.observed_bucket_stop_loss_start_local_time == time(hour=11)
    assert config.execution.observed_bucket_stop_loss_confirmation_minutes == 75
    assert config.execution.observed_bucket_stop_loss_fallback_local_time == time(
        hour=15,
        minute=30,
    )
    assert config.execution.buy_yes is True
    assert config.execution.buy_no is False
    assert config.execution.buy_no_min_entry_price == Decimal("0.60")
    assert config.execution.breakout_buy_no_max_entry_price == Decimal("0.95")
    assert config.risk.city_high_accuracy_cities == ["london", "seattle"]
    assert config.risk.city_high_accuracy_multiplier == Decimal("1.10")
    assert config.risk.city_conservative_cities == ["houston", "jakarta"]
    assert config.risk.city_conservative_multiplier == Decimal("0.90")
    assert config.risk.city_hot_bias_cities == ["tokyo", "busan"]
    assert config.risk.city_cold_bias_cities == ["san francisco", "new york"]
    assert config.risk.ordinary_price_band_le_090_multiplier == Decimal("1.30")
    assert config.risk.ordinary_price_band_le_093_multiplier == Decimal("1.05")
    assert config.risk.ordinary_price_band_le_095_multiplier == Decimal("0.80")
    assert config.risk.ordinary_price_band_le_096_multiplier == Decimal("0.55")
    assert config.risk.max_global_notional_usd == Decimal("120")
    assert config.runtime.mode is TemperatureRuntimeMode.PAPER
    assert config.runtime.observation_audit_jsonl is None


def test_load_temperature_strategy_config_allows_global_scan_without_target_cities() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_target_cities="",
        polymarket_temperature_global_top_k_buckets=10,
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.universe.target_cities == []
    assert config.universe.global_top_k_buckets == 10


def test_load_temperature_strategy_config_uses_max_days_ahead() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_max_days_ahead=1,
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.universe.max_days_ahead == 1


def test_load_temperature_strategy_config_reads_blacklist_without_removing_overlapping_targets() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai, London",
        polymarket_temperature_blacklist_cities="Shenzhen, Shanghai",
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.universe.target_cities == ["Shanghai", "London"]
    assert config.universe.blacklist_cities == ["Shenzhen", "Shanghai"]


def test_load_temperature_strategy_config_rejects_overlapping_directional_bias_cities() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_city_hot_bias_cities="Tokyo, NYC",
        polymarket_temperature_city_cold_bias_cities="new york, Shanghai",
    )

    with pytest.raises(
        ConfigurationError,
        match="city_hot_bias_cities and city_cold_bias_cities must not overlap: new york",
    ):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_uses_calibration_table_path() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_calibration_table_json=".runtime/temperature/calibration.json",
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.forecast.calibration_table_json is not None
    assert config.forecast.calibration_table_json.name == "calibration.json"


def test_load_temperature_strategy_config_uses_alpha_manifest_path() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_alpha_enabled=True,
        polymarket_temperature_alpha_manifest_json=".runtime/temperature/models/model_manifest.json",
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.alpha.enabled is True
    assert config.alpha.manifest_json is not None
    assert config.alpha.manifest_json.name == "model_manifest.json"


def test_load_temperature_strategy_config_uses_observation_audit_path() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_observation_audit_jsonl=".runtime/temperature/observations.jsonl",
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.runtime.observation_audit_jsonl is not None
    assert config.runtime.observation_audit_jsonl.name == "observations.jsonl"


def test_load_temperature_strategy_config_reads_buy_no_toggle() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_buy_no=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.execution.buy_no is True


def test_load_temperature_strategy_config_accepts_five_second_t1() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_t1_seconds=5,
        polymarket_temperature_min_quote_lifetime_seconds=5,
        polymarket_temperature_max_quote_age_seconds=1800,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.execution.t1_seconds == 5
    assert config.execution.min_quote_lifetime_seconds == 5


def test_load_temperature_strategy_config_reads_buy_yes_toggle() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=False,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.execution.buy_yes is False


def test_load_temperature_strategy_config_reads_buy_no_min_entry_price() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_buy_no_min_entry_price=Decimal("0.72"),
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.execution.buy_no_min_entry_price == Decimal("0.72")


def test_load_temperature_strategy_config_reads_breakout_buy_no_max_entry_price() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_breakout_buy_no_max_entry_price=Decimal("0.97"),
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.execution.breakout_buy_no_max_entry_price == Decimal("0.97")


def test_load_temperature_strategy_config_rejects_buy_no_floor_above_ceiling() -> None:
    settings = EnvSettings(
        polymarket_temperature_mode="paper",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_buy_no_min_entry_price=Decimal("0.96"),
        polymarket_temperature_buy_no_max_entry_price=Decimal("0.95"),
    )

    with pytest.raises(ConfigurationError):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_validates_quorum() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_forecast_providers="open_meteo,icon",
        polymarket_temperature_forecast_min_quorum=3,
        polymarket_temperature_buy_yes=True,
    )

    with pytest.raises(ConfigurationError):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_validates_quorum_against_primary_provider_count() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_forecast_providers="open_meteo,windy",
        polymarket_temperature_forecast_min_quorum=2,
        polymarket_temperature_buy_yes=True,
    )

    with pytest.raises(ConfigurationError):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_reads_same_day_observation_guard_settings() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_same_day_observation_guard_local_time="10:30",
        polymarket_temperature_same_day_observation_max_age_minutes=50,
        polymarket_temperature_same_day_observation_min_points_after_guard=3,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.forecast.same_day_observation_guard_local_time == time(hour=10, minute=30)
    assert config.forecast.same_day_observation_max_age_minutes == 50
    assert config.forecast.same_day_observation_min_points_after_guard == 3


def test_load_temperature_strategy_config_reads_supplementary_observation_sources() -> None:
    settings = EnvSettings(
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_supplementary_observation_sources="aviationweather",
        polymarket_temperature_supplementary_observation_timeout_seconds=1.5,
        polymarket_temperature_supplementary_observation_alert_delta_c=Decimal("1.2"),
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.forecast.supplementary_observation_sources == ["aviationweather"]
    assert config.forecast.supplementary_observation_timeout_seconds == 1.5
    assert config.forecast.supplementary_observation_alert_delta_c == Decimal("1.2")


def test_load_temperature_strategy_config_rejects_unknown_supplementary_observation_source() -> None:
    settings = EnvSettings(
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_supplementary_observation_sources="unknown",
    )

    with pytest.raises(ConfigurationError, match="unsupported supplementary observation sources"):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_rejects_nonpositive_supplementary_timeout() -> None:
    settings = EnvSettings(
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_supplementary_observation_timeout_seconds=0,
    )

    with pytest.raises(ConfigurationError, match="supplementary_observation_timeout_seconds"):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_rejects_nonpositive_supplementary_alert_delta() -> None:
    settings = EnvSettings(
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_supplementary_observation_alert_delta_c=Decimal("0"),
    )

    with pytest.raises(ConfigurationError, match="supplementary_observation_alert_delta_c"):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_reads_observed_bucket_stop_loss_settings() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_observed_bucket_stop_loss_start_local_time="12:00",
        polymarket_temperature_observed_bucket_stop_loss_confirmation_minutes=45,
        polymarket_temperature_observed_bucket_stop_loss_fallback_local_time="15:15",
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.execution.observed_bucket_stop_loss_start_local_time == time(hour=12)
    assert config.execution.observed_bucket_stop_loss_confirmation_minutes == 45
    assert config.execution.observed_bucket_stop_loss_fallback_local_time == time(
        hour=15,
        minute=15,
    )


def test_load_temperature_strategy_config_rejects_negative_observed_bucket_confirmation() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_buy_yes=True,
        polymarket_temperature_observed_bucket_stop_loss_confirmation_minutes=-1,
    )

    with pytest.raises(
        ConfigurationError,
        match="observed_bucket_stop_loss_confirmation_minutes",
    ):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_accepts_retired_risk_caps() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="Shanghai",
        polymarket_temperature_max_order_notional_usd=Decimal("50"),
        polymarket_temperature_max_bucket_notional_usd=Decimal("40"),
        polymarket_temperature_buy_yes=True,
    )

    config = load_temperature_strategy_config(env_settings=settings)

    assert config.risk.max_order_notional_usd == Decimal("50")
    assert config.risk.max_bucket_notional_usd == Decimal("40")


def test_load_temperature_strategy_config_rejects_non_positive_global_top_k() -> None:
    settings = EnvSettings(
        polymarket_temperature_global_top_k_buckets=0,
        polymarket_temperature_buy_yes=True,
    )

    with pytest.raises(ConfigurationError):
        load_temperature_strategy_config(env_settings=settings)


def test_load_temperature_strategy_config_rejects_negative_max_days_ahead() -> None:
    settings = EnvSettings(
        polymarket_temperature_max_days_ahead=-1,
        polymarket_temperature_buy_yes=True,
    )

    with pytest.raises(ConfigurationError):
        load_temperature_strategy_config(env_settings=settings)
