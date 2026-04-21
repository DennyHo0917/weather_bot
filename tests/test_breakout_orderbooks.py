from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pm_path_arb.marketdata.breakout_orderbooks import BreakoutTopBookCache


def _payload(token_id: str) -> dict:
    return {
        "market": f"market-{token_id}",
        "asset_id": token_id,
        "timestamp": "1710000000000",
        "bids": [
            {"price": "0.45", "size": "8"},
            {"price": "0.44", "size": "6"},
            {"price": "0.43", "size": "5"},
        ],
        "asks": [
            {"price": "0.55", "size": "7"},
            {"price": "0.56", "size": "9"},
            {"price": "0.57", "size": "4"},
        ],
    }


def test_breakout_top_book_cache_keeps_only_top_two_levels() -> None:
    cache = BreakoutTopBookCache()
    cache.seed_payloads([_payload("token-1")])

    snapshot = cache.get("token-1")

    assert [level.price for level in snapshot.bid_levels] == [Decimal("0.45"), Decimal("0.44")]
    assert [level.price for level in snapshot.ask_levels] == [Decimal("0.55"), Decimal("0.56")]
    assert snapshot.best_bid == Decimal("0.45")
    assert snapshot.best_ask == Decimal("0.55")
    assert snapshot.needs_resync is False


def test_breakout_top_book_cache_marks_resync_when_tracked_level_is_removed() -> None:
    cache = BreakoutTopBookCache()
    cache.seed_payloads([_payload("token-1")])

    cache.apply_message(
        {
            "event_type": "price_change",
            "timestamp": "1710000005000",
            "price_changes": [
                {
                    "asset_id": "token-1",
                    "price": "0.55",
                    "size": "0",
                    "side": "SELL",
                }
            ],
        }
    )

    snapshot = cache.get("token-1")

    assert snapshot.needs_resync is True
    assert [level.price for level in snapshot.ask_levels] == [Decimal("0.56")]


def test_breakout_top_book_cache_promotes_better_price_change_into_top_two() -> None:
    cache = BreakoutTopBookCache()
    cache.seed_payloads([_payload("token-1")])

    cache.apply_message(
        {
            "event_type": "price_change",
            "timestamp": "1710000005000",
            "price_changes": [
                {
                    "asset_id": "token-1",
                    "price": "0.46",
                    "size": "3",
                    "side": "BUY",
                }
            ],
        }
    )

    snapshot = cache.get("token-1")

    assert [level.price for level in snapshot.bid_levels] == [Decimal("0.46"), Decimal("0.45")]
    assert snapshot.needs_resync is False


def test_breakout_top_book_cache_preserves_exported_local_timestamp_staleness() -> None:
    cache = BreakoutTopBookCache()
    payload = _payload("token-stale")
    payload["local_timestamp"] = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()

    cache.seed_payloads([payload])

    assert cache.is_stale("token-stale", 1500) is True


def test_breakout_top_book_cache_does_not_overwrite_newer_seed_with_older_payload() -> None:
    cache = BreakoutTopBookCache()
    newer_payload = _payload("token-1")
    newer_payload["local_timestamp"] = datetime(2026, 4, 21, 9, 0, tzinfo=UTC).isoformat()
    older_payload = _payload("token-1")
    older_payload["local_timestamp"] = datetime(2026, 4, 21, 8, 59, tzinfo=UTC).isoformat()
    older_payload["bids"] = [{"price": "0.44", "size": "8"}]
    older_payload["asks"] = [{"price": "0.56", "size": "7"}]

    cache.seed_payloads([newer_payload])
    cache.seed_payloads([older_payload])

    snapshot = cache.get("token-1")

    assert snapshot.best_bid == Decimal("0.45")
    assert snapshot.best_ask == Decimal("0.55")
    assert snapshot.ts_local == datetime(2026, 4, 21, 9, 0, tzinfo=UTC)
