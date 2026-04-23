from pm_path_arb.infra.polymarket.data_api import PolymarketDataApiClientAdapter


class _FakeResponse:
    def __init__(self, payload) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload


class _FakeHttpClient:
    def __init__(self) -> None:
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, params))
        if path == "/value":
            return _FakeResponse([{"user": params["user"], "value": 12.5}])
        return _FakeResponse([])


def test_data_api_adapter_builds_position_queries_against_official_paths() -> None:
    fake_client = _FakeHttpClient()
    adapter = PolymarketDataApiClientAdapter(
        host="https://data-api.polymarket.com",
        http_client=fake_client,  # type: ignore[arg-type]
    )

    adapter.get_positions(
        user="0xfunder",
        market_id="condition-1",
        event_id="event-1",
        size_threshold=0.5,
        redeemable=False,
        mergeable=True,
        limit=50,
        offset=10,
    )
    adapter.get_closed_positions(user="0xfunder")

    assert fake_client.calls[0][0] == "/positions"
    assert fake_client.calls[0][1]["market"] == "condition-1"
    assert fake_client.calls[0][1]["eventId"] == "event-1"
    assert fake_client.calls[0][1]["redeemable"] == "false"
    assert fake_client.calls[0][1]["mergeable"] == "true"
    assert fake_client.calls[1][0] == "/closed-positions"


def test_data_api_adapter_builds_activity_and_value_queries() -> None:
    fake_client = _FakeHttpClient()
    adapter = PolymarketDataApiClientAdapter(
        host="https://data-api.polymarket.com",
        http_client=fake_client,  # type: ignore[arg-type]
    )

    value = adapter.get_value(user="0xfunder")
    adapter.get_activity(
        user="0xfunder",
        market_id="condition-1",
        event_id="event-1",
        activity_type="TRADE",
        side="BUY",
        limit=25,
        offset=5,
        start_ts=100,
        end_ts=200,
    )

    assert value[0]["value"] == 12.5
    assert fake_client.calls[1][0] == "/activity"
    assert fake_client.calls[1][1]["type"] == "TRADE"
    assert fake_client.calls[1][1]["side"] == "BUY"


def test_data_api_adapter_builds_trades_query() -> None:
    fake_client = _FakeHttpClient()
    adapter = PolymarketDataApiClientAdapter(
        host="https://data-api.polymarket.com",
        http_client=fake_client,  # type: ignore[arg-type]
    )

    adapter.get_trades(
        user="0xfunder",
        market_id="condition-1",
        event_id="event-1",
        side="BUY",
        taker_only=True,
        filter_type="TOKENS",
        filter_amount=25,
        limit=10,
        offset=3,
    )

    assert fake_client.calls[0][0] == "/trades"
    assert fake_client.calls[0][1]["user"] == "0xfunder"
    assert fake_client.calls[0][1]["market"] == "condition-1"
    assert fake_client.calls[0][1]["eventId"] == "event-1"
    assert fake_client.calls[0][1]["side"] == "BUY"
    assert fake_client.calls[0][1]["takerOnly"] == "true"
    assert fake_client.calls[0][1]["filterType"] == "TOKENS"
    assert fake_client.calls[0][1]["filterAmount"] == 25
