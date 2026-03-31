from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, SecretStr, model_validator

from pm_path_arb.common.types import SignatureType


class WalletContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signature_type: SignatureType
    signer_address: str
    funder_address: str | None = None
    signer_private_key: SecretStr | None = None

    @model_validator(mode="after")
    def validate_wallet_model(self) -> "WalletContext":
        if self.signature_type == SignatureType.PROXY_WALLET:
            if not self.funder_address:
                raise ValueError("funder_address is required when signature_type=2")
            if self.signer_address.lower() == self.funder_address.lower():
                raise ValueError("proxy wallet mode requires signer_address and funder_address to differ")
        return self

    @property
    def account_address(self) -> str:
        return self.funder_address or self.signer_address


class ApiCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    secret: SecretStr
    passphrase: SecretStr
    created_at: datetime

