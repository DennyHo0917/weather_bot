from datetime import datetime, timezone

import pytest
from pydantic import SecretStr

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.security import ApiCredentials, WalletContext
from pm_path_arb.common.types import SignatureType
from pm_path_arb.infra.polymarket.auth import InMemoryAuthCredentialStore
from pm_path_arb.infra.polymarket.clob_trading import ClobTradingClientAdapter


class FakeSdkClient:
    instances = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.creds = kwargs.get("creds")
        self.created_orders = []
        self.posted_orders = []
        FakeSdkClient.instances.append(self)

    def create_or_derive_api_creds(self, nonce=None):
        return type(
            "SdkCreds",
            (),
            {
                "api_key": "api-key",
                "api_secret": "api-secret",
                "api_passphrase": "api-passphrase",
            },
        )()

    def create_order(self, order_args, options=None):
        self.created_orders.append((order_args, options))
        return {"signed": True, "token_id": order_args.token_id, "side": order_args.side}

    def post_order(self, order, orderType="GTC"):
        self.posted_orders.append((order, orderType))
        return {"success": True, "orderID": "order-1", "orderType": orderType, "order": order}

    def cancel(self, order_id):
        return {"canceled": [order_id]}

    def cancel_orders(self, order_ids):
        return {"canceled": order_ids}

    def cancel_all(self):
        return {"canceled": "all"}

    def cancel_market_orders(self, market="", asset_id=""):
        return {"market": market, "asset_id": asset_id}

    def get_order(self, order_id):
        return {"id": order_id}

    def get_orders(self, params=None, next_cursor="MA=="):
        return [{"id": "open-1", "market": params.market, "asset_id": params.asset_id}]

    def get_trades(self, params=None, next_cursor="MA=="):
        return [{"id": params.id, "market": params.market, "asset_id": params.asset_id}]

    def get_balance_allowance(self, params=None):
        return {"asset_type": params.asset_type, "token_id": params.token_id, "signature_type": params.signature_type}

    def update_balance_allowance(self, params=None):
        return {"updated": True, "asset_type": params.asset_type, "token_id": params.token_id, "signature_type": params.signature_type}

    def get_api_keys(self):
        return {"data": [{"key": "api-key"}]}

    def delete_api_key(self):
        return {"deleted": True}


def _wallet_context() -> WalletContext:
    return WalletContext(
        signature_type=SignatureType.PROXY_WALLET,
        signer_address="0x1111111111111111111111111111111111111111",
        funder_address="0x2222222222222222222222222222222222222222",
        signer_private_key=SecretStr("0xabc123"),
    )


def _store() -> InMemoryAuthCredentialStore:
    return InMemoryAuthCredentialStore(
        ApiCredentials(
            key="api-key",
            secret="api-secret",
            passphrase="api-passphrase",
            created_at=datetime.now(timezone.utc),
        )
    )


def test_live_adapter_requires_signer_private_key() -> None:
    with pytest.raises(ConfigurationError):
        ClobTradingClientAdapter(
            host="https://clob.polymarket.com",
            chain_id=137,
            wallet_context=WalletContext(
                signature_type=SignatureType.PROXY_WALLET,
                signer_address="0x1111111111111111111111111111111111111111",
                funder_address="0x2222222222222222222222222222222222222222",
            ),
            credential_store=InMemoryAuthCredentialStore(),
            client_factory=FakeSdkClient,
        )


def test_create_or_derive_api_credentials_persists_and_uses_proxy_wallet_mode() -> None:
    FakeSdkClient.instances.clear()
    store = InMemoryAuthCredentialStore()
    adapter = ClobTradingClientAdapter(
        host="https://clob.polymarket.com",
        chain_id=137,
        wallet_context=_wallet_context(),
        credential_store=store,
        client_factory=FakeSdkClient,
    )

    creds = adapter.create_or_derive_api_credentials(nonce=7)

    assert creds.key == "api-key"
    assert store.load() is not None
    assert FakeSdkClient.instances[-1].kwargs["signature_type"] == 2
    assert FakeSdkClient.instances[-1].kwargs["funder"] == "0x2222222222222222222222222222222222222222"


def test_submit_signed_order_builds_order_and_posts_with_level_2_credentials() -> None:
    FakeSdkClient.instances.clear()
    adapter = ClobTradingClientAdapter(
        host="https://clob.polymarket.com",
        chain_id=137,
        wallet_context=_wallet_context(),
        credential_store=_store(),
        client_factory=FakeSdkClient,
    )

    response = adapter.submit_signed_order(
        {
            "order_args": {
                "token_id": "token-1",
                "price": "0.51",
                "size": "10",
                "side": "buy",
            },
            "order_type": "GTC",
            "options": {"tick_size": "0.01", "neg_risk": True},
        }
    )

    assert response["success"] is True
    assert response["orderType"] == "GTC"
    assert response["order"]["token_id"] == "token-1"
    assert FakeSdkClient.instances[-1].creds.api_key == "api-key"


def test_level_2_methods_require_stored_credentials() -> None:
    adapter = ClobTradingClientAdapter(
        host="https://clob.polymarket.com",
        chain_id=137,
        wallet_context=_wallet_context(),
        credential_store=InMemoryAuthCredentialStore(),
        client_factory=FakeSdkClient,
    )

    with pytest.raises(ConfigurationError):
        adapter.get_order("order-1")


def test_open_orders_and_cancel_methods_delegate_to_sdk() -> None:
    adapter = ClobTradingClientAdapter(
        host="https://clob.polymarket.com",
        chain_id=137,
        wallet_context=_wallet_context(),
        credential_store=_store(),
        client_factory=FakeSdkClient,
    )

    orders = adapter.get_open_orders(market_id="market-1", asset_id="asset-1")
    cancel_one = adapter.cancel_order("order-1")
    cancel_many = adapter.cancel_orders(["order-1", "order-2"])
    cancel_all = adapter.cancel_all_orders()

    assert orders[0]["market"] == "market-1"
    assert cancel_one["canceled"] == ["order-1"]
    assert cancel_many["canceled"] == ["order-1", "order-2"]
    assert cancel_all["canceled"] == "all"
