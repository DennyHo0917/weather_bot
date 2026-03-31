from datetime import time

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
    assert settings.polymarket_builder_api_key == "builder-key"
