from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from pm_path_arb.domain.services.protocols import AuthCredentialStore
from pm_path_arb.config import EnvSettings, RuntimeConfig, load_runtime_config
from pm_path_arb.infra.logging.setup import configure_logging
from pm_path_arb.infra.metrics.registry import InMemoryMetricsRegistry
from pm_path_arb.infra.polymarket.auth import FileAuthCredentialStore, InMemoryAuthCredentialStore
from pm_path_arb.infra.polymarket.wallet import EnvWalletContextProvider, WalletContext


@dataclass(slots=True)
class BootstrapContext:
    runtime_config: RuntimeConfig
    env_settings: EnvSettings
    wallet_context: WalletContext | None
    auth_store: AuthCredentialStore
    logger: logging.Logger
    metrics: InMemoryMetricsRegistry


def bootstrap(config_dir: Path | None = None) -> BootstrapContext:
    env_settings = EnvSettings()
    runtime_config = load_runtime_config(config_dir, env_settings=env_settings)
    logger = configure_logging(
        level=env_settings.app_log_level or runtime_config.app.log_level,
        stdout=env_settings.app_log_stdout,
        log_file=env_settings.app_log_file,
        error_log_file=env_settings.app_error_log_file,
        max_bytes=env_settings.app_log_max_bytes,
        backup_count=env_settings.app_log_backup_count,
    )
    metrics = InMemoryMetricsRegistry()
    auth_store: AuthCredentialStore
    if env_settings.polymarket_api_credentials_json:
        auth_store = FileAuthCredentialStore.from_env_settings(env_settings)
    else:
        auth_store = InMemoryAuthCredentialStore.from_env_settings(env_settings)
    wallet_provider = EnvWalletContextProvider(env_settings)

    wallet_context = wallet_provider.maybe_get_wallet_context()
    if wallet_context is None:
        logger.warning("wallet context not configured; live trading remains disabled")

    return BootstrapContext(
        runtime_config=runtime_config,
        env_settings=env_settings,
        wallet_context=wallet_context,
        auth_store=auth_store,
        logger=logger,
        metrics=metrics,
    )
