from datetime import datetime, timezone
from decimal import Decimal

from pydantic import SecretStr

from pm_path_arb.common.security import ApiCredentials, WalletContext
from pm_path_arb.common.types import SignatureType
from pm_path_arb.portfolio import LivePortfolioService


class _FakeDataApiClient:
    def __init__(self) -> None:
        self.calls = []

    def get_positions(self, **kwargs):
        self.calls.append(("positions", kwargs))
        return [
            {
                "proxyWallet": kwargs["user"],
                "asset": "asset-yes",
                "eventId": "event-1",
                "conditionId": "condition-1",
                "size": "10",
                "avgPrice": "0.42",
                "currentValue": "5.3",
                "title": "Example market",
                "outcome": "Yes",
            }
        ]

    def get_closed_positions(self, **kwargs):
        self.calls.append(("closed_positions", kwargs))
        return [
            {
                "proxyWallet": kwargs["user"],
                "asset": "asset-no",
                "conditionId": "condition-1",
                "eventId": "event-1",
                "size": "0",
                "avgPrice": "0.18",
                "title": "Closed market",
                "outcome": "No",
            }
        ]

    def get_activity(self, **kwargs):
        self.calls.append(("activity", kwargs))
        return [
            {
                "id": "activity-1",
                "proxyWallet": kwargs["user"],
                "type": kwargs.get("activity_type") or "TRADE",
                "conditionId": "condition-1",
                "asset": "asset-yes",
                "size": "5",
                "usdcSize": "2.1",
                "price": "0.42",
                "title": "Example market",
                "timestamp": "2026-03-24T00:00:00Z",
            }
        ]

    def get_value(self, **kwargs):
        self.calls.append(("value", kwargs))
        return [{"user": kwargs["user"], "value": "123.45"}]


class _FakeTradingClient:
    def __init__(self, *, credentials_loaded: bool = True, order_owner: str | None = None) -> None:
        self._credentials_loaded = credentials_loaded
        self._order_owner = order_owner
        self.calls = []

    def load_api_credentials(self):
        if not self._credentials_loaded:
            return None
        return ApiCredentials(
            key="api-key",
            secret=SecretStr("api-secret"),
            passphrase=SecretStr("api-passphrase"),
            created_at=datetime.now(timezone.utc),
        )

    def get_open_orders(self, **kwargs):
        self.calls.append(("open_orders", kwargs))
        return [{"id": "order-1", "market": "condition-1", "owner": self._order_owner}]


def _wallet_context() -> WalletContext:
    return WalletContext(
        signature_type=SignatureType.PROXY_WALLET,
        signer_address="0x1111111111111111111111111111111111111111",
        funder_address="0x2222222222222222222222222222222222222222",
        signer_private_key=SecretStr("0xabc123"),
    )


def test_live_portfolio_snapshot_uses_funder_address_for_positions_and_orders() -> None:
    data_api = _FakeDataApiClient()
    trading = _FakeTradingClient(
        credentials_loaded=True,
        order_owner="0x2222222222222222222222222222222222222222",
    )
    service = LivePortfolioService(
        wallet_context=_wallet_context(),
        data_api_client=data_api,
        trading_client=trading,
    )

    snapshot = service.snapshot(
        include_closed_positions=True,
        include_activity=True,
        market_id="condition-1",
        event_id="event-1",
        activity_type="TRADE",
    )

    assert snapshot.funder_address == "0x2222222222222222222222222222222222222222"
    assert snapshot.total_value_usd == Decimal("123.45")
    assert snapshot.api_credentials_loaded is True
    assert len(snapshot.current_positions) == 1
    assert len(snapshot.closed_positions) == 1
    assert len(snapshot.recent_activity) == 1
    assert len(snapshot.open_orders) == 1


def test_live_portfolio_reconcile_flags_funder_mismatches_and_missing_auth() -> None:
    data_api = _FakeDataApiClient()

    def mismatched_positions(**kwargs):
        payload = _FakeDataApiClient().get_positions(**kwargs)
        payload[0]["proxyWallet"] = "0x9999999999999999999999999999999999999999"
        return payload

    def mismatched_activity(**kwargs):
        payload = _FakeDataApiClient().get_activity(**kwargs)
        payload[0]["proxyWallet"] = "0x8888888888888888888888888888888888888888"
        return payload

    data_api.get_positions = mismatched_positions  # type: ignore[method-assign]
    data_api.get_activity = mismatched_activity  # type: ignore[method-assign]

    service = LivePortfolioService(
        wallet_context=_wallet_context(),
        data_api_client=data_api,
        trading_client=_FakeTradingClient(credentials_loaded=False),
    )

    report = service.reconcile(include_activity=True)

    assert report.api_credentials_loaded is False
    assert report.position_proxy_wallet_mismatches == 1
    assert report.activity_proxy_wallet_mismatches == 1
    assert report.open_order_count == 0
