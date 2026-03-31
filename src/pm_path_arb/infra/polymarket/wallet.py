from __future__ import annotations

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.security import WalletContext
from pm_path_arb.config.settings import EnvSettings


class EnvWalletContextProvider:
    def __init__(self, settings: EnvSettings) -> None:
        self._settings = settings

    def maybe_get_wallet_context(self) -> WalletContext | None:
        if not self._settings.polymarket_signer_address:
            return None
        return self.get_wallet_context()

    def get_wallet_context(self) -> WalletContext:
        if not self._settings.polymarket_signer_address:
            raise ConfigurationError("POLYMARKET_SIGNER_ADDRESS is required for wallet context")

        return WalletContext(
            signature_type=self._settings.polymarket_signature_type,
            signer_address=self._settings.polymarket_signer_address,
            funder_address=self._settings.polymarket_funder_address,
            signer_private_key=self._settings.polymarket_signer_private_key,
        )
