from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import SecretStr

from pm_path_arb.common.security import WalletContext
from pm_path_arb.common.types import SignatureType


@pytest.fixture
def proxy_wallet_context() -> WalletContext:
    return WalletContext(
        signature_type=SignatureType.PROXY_WALLET,
        signer_address="0x1111111111111111111111111111111111111111",
        funder_address="0x2222222222222222222222222222222222222222",
        signer_private_key=SecretStr("0xabc123"),
    )


@pytest.fixture
def fixed_now() -> datetime:
    return datetime(2026, 3, 24, tzinfo=timezone.utc)
