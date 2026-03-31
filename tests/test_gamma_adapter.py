from pm_path_arb.infra.polymarket.gamma import GammaClientAdapter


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
        if path == "/markets/market-1":
            return _FakeResponse({"id": "market-1", "conditionId": "0xabc"})
        return _FakeResponse([])


def test_gamma_adapter_supports_get_market() -> None:
    client = _FakeHttpClient()
    adapter = GammaClientAdapter(
        host="https://gamma-api.polymarket.com",
        http_client=client,  # type: ignore[arg-type]
    )

    market = adapter.get_market("market-1")

    assert market["id"] == "market-1"
    assert client.calls[0][0] == "/markets/market-1"
