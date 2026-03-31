import pytest

from pm_path_arb.common.security import WalletContext
from pm_path_arb.common.types import SignatureType


def test_proxy_wallet_requires_funder_address() -> None:
    with pytest.raises(ValueError):
        WalletContext(
            signature_type=SignatureType.PROXY_WALLET,
            signer_address="0x1111111111111111111111111111111111111111",
        )


def test_proxy_wallet_requires_distinct_signer_and_funder() -> None:
    with pytest.raises(ValueError):
        WalletContext(
            signature_type=SignatureType.PROXY_WALLET,
            signer_address="0x1111111111111111111111111111111111111111",
            funder_address="0x1111111111111111111111111111111111111111",
        )
