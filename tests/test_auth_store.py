from datetime import datetime, timezone

from pydantic import SecretStr

from pm_path_arb.common.security import ApiCredentials
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.infra.polymarket.auth import FileAuthCredentialStore, InMemoryAuthCredentialStore


def _credentials() -> ApiCredentials:
    return ApiCredentials(
        key="api-key",
        secret=SecretStr("api-secret"),
        passphrase=SecretStr("api-passphrase"),
        created_at=datetime(2026, 3, 24, tzinfo=timezone.utc),
    )


def test_in_memory_auth_store_reads_seed_from_env_settings() -> None:
    store = InMemoryAuthCredentialStore.from_env_settings(
        EnvSettings(
            polymarket_api_key="api-key",
            polymarket_api_secret="api-secret",
            polymarket_api_passphrase="api-passphrase",
        )
    )

    loaded = store.load()

    assert loaded is not None
    assert loaded.key == "api-key"
    assert loaded.secret.get_secret_value() == "api-secret"


def test_file_auth_store_round_trips_credentials(tmp_path) -> None:
    store = FileAuthCredentialStore(tmp_path / "creds.json")
    store.save(_credentials())

    loaded = store.load()

    assert loaded is not None
    assert loaded.key == "api-key"
    assert loaded.passphrase.get_secret_value() == "api-passphrase"


def test_file_auth_store_can_seed_from_env_settings(tmp_path) -> None:
    store = FileAuthCredentialStore.from_env_settings(
        EnvSettings(
            polymarket_api_key="api-key",
            polymarket_api_secret="api-secret",
            polymarket_api_passphrase="api-passphrase",
            polymarket_api_credentials_json=str(tmp_path / "creds.json"),
        )
    )

    loaded = store.load()

    assert loaded is not None
    assert loaded.key == "api-key"
    assert store.path.exists()
