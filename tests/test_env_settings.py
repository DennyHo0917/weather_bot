from datetime import time
from decimal import Decimal

from pm_path_arb.config.settings import EnvSettings


def test_env_settings_parse_single_file_weather_fields() -> None:
    settings = EnvSettings(
        polymarket_target_cities="San Francisco, New York, Tokyo, San Francisco",
        polymarket_local_order_time="2",
        polymarket_shares_per_bucket="15",
        polymarket_order_check_interval_minutes=7,
        polymarket_redeem_check_interval_minutes=45,
        polymarket_live_action="weather_cycle",
        polymarket_automation_enabled=True,
        polymarket_automation_mode="live_execute",
        polymarket_builder_code="0x" + "34" * 32,
        polymarket_builder_api_key="builder-key",
        polymarket_builder_secret="builder-secret",
        polymarket_builder_passphrase="builder-passphrase",
    )

    assert settings.polymarket_target_city_names == ["San Francisco", "New York", "Tokyo"]
    assert settings.polymarket_local_order_time_value == time(hour=2)
    assert settings.polymarket_shares_per_bucket == "15"
    assert settings.polymarket_order_check_interval_minutes == 7
    assert settings.polymarket_redeem_check_interval_minutes == 45
    assert settings.polymarket_live_action == "weather_cycle"
    assert settings.polymarket_automation_enabled is True
    assert settings.polymarket_automation_mode == "live_execute"
    assert settings.polymarket_builder_code == "0x" + "34" * 32
    assert settings.polymarket_builder_api_key == "builder-key"


def test_env_settings_parse_temperature_runtime_fields() -> None:
    settings = EnvSettings(
        polymarket_temperature_target_cities="London, Shanghai, London",
        polymarket_temperature_local_start_time="7:30",
        polymarket_temperature_breakout_universe_refresh_seconds=10,
        polymarket_temperature_buy_yes=False,
        polymarket_temperature_buy_no=True,
        polymarket_temperature_breakout_enabled=False,
        polymarket_temperature_pullback_enabled=True,
        polymarket_temperature_buy_no_max_entry_price="0.91",
        polymarket_temperature_breakout_buy_no_max_entry_price="0.96",
        polymarket_temperature_order_shares="25",
        polymarket_temperature_breakout_order_shares="40",
        polymarket_temperature_pullback_order_shares="12",
        polymarket_temperature_forecast_providers="open_meteo, noaa_gfs, icon, open_meteo",
        polymarket_temperature_observed_bucket_stop_loss_start_local_time="12:00",
        polymarket_temperature_session_step_count=5,
        polymarket_temperature_calibration_table_json=".runtime/temperature/calibration.json",
        polymarket_temperature_alpha_enabled=True,
        polymarket_temperature_alpha_manifest_json=".runtime/temperature/models/model_manifest.json",
    )

    assert settings.polymarket_temperature_target_city_names == ["London", "Shanghai"]
    assert settings.polymarket_temperature_local_start_time_value == time(hour=7, minute=30)
    assert settings.polymarket_temperature_breakout_universe_refresh_seconds == 10
    assert settings.polymarket_temperature_buy_yes is False
    assert settings.polymarket_temperature_buy_no is True
    assert settings.polymarket_temperature_breakout_enabled is False
    assert settings.polymarket_temperature_pullback_enabled is True
    assert settings.polymarket_temperature_buy_no_max_entry_price == Decimal("0.91")
    assert settings.polymarket_temperature_breakout_buy_no_max_entry_price == Decimal("0.96")
    assert settings.polymarket_temperature_order_shares == 25
    assert settings.polymarket_temperature_breakout_order_shares == 40
    assert settings.polymarket_temperature_pullback_order_shares == 12
    assert settings.polymarket_temperature_forecast_provider_ids == ["open_meteo", "noaa_gfs", "icon"]
    assert settings.polymarket_temperature_observed_bucket_stop_loss_start_local_time_value == time(hour=12)
    assert settings.polymarket_temperature_session_step_count == 5
    assert settings.polymarket_temperature_calibration_table_path is not None
    assert settings.polymarket_temperature_calibration_table_path.name == "calibration.json"
    assert settings.polymarket_temperature_alpha_enabled is True
    assert settings.polymarket_temperature_alpha_manifest_path is not None
    assert settings.polymarket_temperature_alpha_manifest_path.name == "model_manifest.json"


def test_env_settings_parse_user_watch_fields() -> None:
    settings = EnvSettings(
        polymarket_user_watch_address="0x331bf91c132af9d921e1908ca0979363fc47193f",
        polymarket_user_watch_poll_interval_seconds=1.5,
        polymarket_user_watch_trades_limit=25,
        polymarket_user_watch_state_json=".runtime/user-watch.json",
    )

    assert settings.polymarket_user_watch_address == "0x331bf91c132af9d921e1908ca0979363fc47193f"
    assert settings.polymarket_user_watch_poll_interval_seconds == 1.5
    assert settings.polymarket_user_watch_trades_limit == 25
    assert settings.polymarket_user_watch_state_path is not None
    assert settings.polymarket_user_watch_state_path.name == "user-watch.json"
