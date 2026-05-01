from __future__ import annotations

from datetime import UTC, datetime

from pm_path_arb.marketdata.orderbooks import LocalOrderBookCache


def _orderbook_payload(token_id: str) -> dict:
    return {
        "market": f"market-{token_id}",
        "asset_id": token_id,
        "timestamp": "1710000000000",
        "min_order_size": "1",
        "tick_size": "0.01",
        "neg_risk": False,
        "bids": [{"price": "0.45", "size": "10"}],
        "asks": [{"price": "0.55", "size": "10"}],
    }


class _RecordingPublicClient:
    def __init__(self, *, fail_batch_on_token: str | None = None) -> None:
        self.fail_batch_on_token = fail_batch_on_token
        self.orderbooks_calls: list[list[str]] = []
        self.orderbook_calls: list[str] = []

    def get_orderbooks(self, token_ids: list[str]) -> list[dict]:
        self.orderbooks_calls.append(list(token_ids))
        if self.fail_batch_on_token is not None and self.fail_batch_on_token in token_ids:
            raise RuntimeError("batch failed")
        return [_orderbook_payload(token_id) for token_id in token_ids]

    def get_orderbook(self, token_id: str) -> dict:
        self.orderbook_calls.append(token_id)
        if token_id == self.fail_batch_on_token:
            raise RuntimeError("single failed")
        return _orderbook_payload(token_id)

    def get_fee_rate(self, token_id: str) -> dict:
        return {"base_fee": "1000"}


def test_local_orderbook_cache_prefetch_batches_bulk_requests() -> None:
    client = _RecordingPublicClient()
    cache = LocalOrderBookCache(client)
    token_ids = [f"token-{index}" for index in range(230)]

    cache.prefetch(token_ids, refresh=True)

    assert len(client.orderbooks_calls) == 3
    assert all(len(batch) <= 100 for batch in client.orderbooks_calls)
    assert client.orderbook_calls == []
    assert cache.get("token-0").best_ask is not None
    assert cache.get("token-229").best_bid is not None


def test_local_orderbook_cache_prefetch_fallback_only_for_failed_batch() -> None:
    failing_token = "token-150"
    client = _RecordingPublicClient(fail_batch_on_token=failing_token)
    cache = LocalOrderBookCache(client)
    token_ids = [f"token-{index}" for index in range(230)]

    cache.prefetch(token_ids, refresh=True)

    failed_batch = next(batch for batch in client.orderbooks_calls if failing_token in batch)
    succeeded_batches = [batch for batch in client.orderbooks_calls if failing_token not in batch]

    assert set(client.orderbook_calls) == set(failed_batch)
    for batch in succeeded_batches:
        assert set(batch).isdisjoint(client.orderbook_calls)


def test_local_orderbook_cache_export_payloads_include_local_timestamp() -> None:
    client = _RecordingPublicClient()
    cache = LocalOrderBookCache(client)
    cache.prefetch(["token-1"], refresh=True)
    snapshot = cache.get("token-1")
    snapshot.orderbook = snapshot.orderbook.model_copy(
        update={"ts_local": datetime(2026, 4, 21, 1, 2, 3, tzinfo=UTC)}
    )

    payloads = cache.export_payloads(["token-1"])

    assert payloads == [
        {
            "market": "market-token-1",
            "asset_id": "token-1",
            "timestamp": "1710000000000",
            "local_timestamp": "2026-04-21T01:02:03+00:00",
            "min_order_size": "1",
            "tick_size": "0.01",
            "neg_risk": False,
            "bids": [{"price": "0.45", "size": "10"}],
            "asks": [{"price": "0.55", "size": "10"}],
        }
    ]


def test_local_orderbook_cache_converts_clob_base_fee_to_ev_fee_rate() -> None:
    client = _RecordingPublicClient()
    cache = LocalOrderBookCache(client)

    assert cache.ensure_fee_rate_bps("token-1") == 500
