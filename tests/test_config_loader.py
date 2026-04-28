from datetime import time

from pm_path_arb.common.types import SignatureType
from pm_path_arb.config.loader import load_runtime_config
from pm_path_arb.config.settings import EnvSettings


def test_load_runtime_config_reads_simplified_env_runtime_shape() -> None:
    settings = EnvSettings(
        polymarket_target_cities="San Francisco,New York,Tokyo",
        polymarket_local_order_time="2",
        polymarket_shares_per_bucket="10",
        polymarket_order_check_interval_minutes=10,
        polymarket_redeem_check_interval_minutes=30,
        polymarket_builder_code="0x" + "56" * 32,
    )

    config = load_runtime_config(env_settings=settings)

    assert config.app.polymarket.signature_type == SignatureType.PROXY_WALLET
    assert config.app.polymarket.clob_host == "https://clob.polymarket.com"
    assert config.app.polymarket.builder_code == "0x" + "56" * 32
    assert config.trading.target_cities == ["San Francisco", "New York", "Tokyo"]
    assert config.trading.local_order_time == time(hour=2)
