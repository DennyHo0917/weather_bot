from __future__ import annotations

from pathlib import Path

from pm_path_arb.app.polymarket_user_trade_watch import (
    PolymarketUserTradeWatchConfig,
    PolymarketUserTradeWatchService,
    UserTradeWatchState,
    advance_watch_state,
    format_trade_notification,
    load_user_trade_watch_state,
    save_user_trade_watch_state,
    select_new_trades,
)


def test_select_new_trades_respects_latest_timestamp_and_trade_keys() -> None:
    current_state = UserTradeWatchState(
        latest_timestamp=100,
        latest_trade_keys=("0xold|100|asset-1|BUY|10|0.5",),
    )
    trades = [
        {
            "transactionHash": "0xnew",
            "timestamp": 101,
            "asset": "asset-2",
            "side": "BUY",
            "size": 25,
            "price": 0.4,
        },
        {
            "transactionHash": "0xold",
            "timestamp": 100,
            "asset": "asset-1",
            "side": "BUY",
            "size": 10,
            "price": 0.5,
        },
    ]

    fresh = select_new_trades(trades, current_state)

    assert len(fresh) == 1
    assert fresh[0]["transactionHash"] == "0xnew"


def test_advance_watch_state_tracks_all_latest_trade_keys() -> None:
    current_state = UserTradeWatchState(
        latest_timestamp=100,
        latest_trade_keys=("0xa|100|a|BUY|1|0.1",),
    )
    trades = [
        {
            "transactionHash": "0xb",
            "timestamp": 101,
            "asset": "asset-2",
            "side": "BUY",
            "size": 2,
            "price": 0.2,
        },
        {
            "transactionHash": "0xc",
            "timestamp": 101,
            "asset": "asset-3",
            "side": "BUY",
            "size": 3,
            "price": 0.3,
        },
    ]

    advanced = advance_watch_state(current_state, trades)

    assert advanced.latest_timestamp == 101
    assert len(advanced.latest_trade_keys) == 2


def test_format_trade_notification_renders_chinese_message() -> None:
    trade = {
        "name": "BeefSlayer",
        "eventSlug": "highest-temperature-in-seoul-on-april-23-2026",
        "title": "Will the highest temperature in Seoul be 19°C on April 23?",
        "outcome": "Yes",
        "size": 1121.5375,
    }

    message = format_trade_notification(
        target_address="0x331bf91c132af9d921e1908ca0979363fc47193f",
        trade=trade,
    )

    assert "监控到 BeefSlayer 新买入成交" in message
    assert "事件：highest temperature in seoul on april 23 2026" in message
    assert "Bucket：Will the highest temperature in Seoul be 19°C on April 23?（Yes）" in message
    assert "买入份额：1121.5375 shares" in message


def test_user_trade_watch_service_seeds_baseline_then_pushes_new_trades(tmp_path: Path) -> None:
    class _FakeDataApiClient:
        def __init__(self) -> None:
            self._calls = 0

        def get_trades(self, **_kwargs):
            self._calls += 1
            if self._calls == 1:
                return [
                    {
                        "transactionHash": "0xold",
                        "timestamp": 100,
                        "asset": "asset-1",
                        "side": "BUY",
                        "size": 10,
                        "price": 0.5,
                        "eventSlug": "sample-event",
                        "title": "Sample bucket",
                        "outcome": "Yes",
                    }
                ]
            return [
                {
                    "transactionHash": "0xnew",
                    "timestamp": 101,
                    "asset": "asset-2",
                    "side": "BUY",
                    "size": 25,
                    "price": 0.4,
                    "eventSlug": "sample-event",
                    "title": "Sample bucket",
                    "outcome": "No",
                },
                {
                    "transactionHash": "0xold",
                    "timestamp": 100,
                    "asset": "asset-1",
                    "side": "BUY",
                    "size": 10,
                    "price": 0.5,
                    "eventSlug": "sample-event",
                    "title": "Sample bucket",
                    "outcome": "Yes",
                },
            ]

    class _FakeTelegramNotifier:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def send_cycle_update(self, *, summary: str, table: str | None = None) -> None:
            assert table is None
            self.calls.append(summary)

    config = PolymarketUserTradeWatchConfig(
        target_address="0x331bf91c132af9d921e1908ca0979363fc47193f",
        poll_interval_seconds=1.5,
        trades_limit=50,
        state_path=tmp_path / "watch-state.json",
    )
    telegram = _FakeTelegramNotifier()
    service = PolymarketUserTradeWatchService(
        config=config,
        data_api_client=_FakeDataApiClient(),  # type: ignore[arg-type]
        telegram_notifier=telegram,
        state=UserTradeWatchState(),
        hydrated=False,
    )

    assert service.poll_once() == 0
    assert telegram.calls == []
    assert service.poll_once() == 1
    assert len(telegram.calls) == 1
    assert "事件：sample event" in telegram.calls[0]
    assert "Bucket：Sample bucket（No）" in telegram.calls[0]
    assert "买入份额：25 shares" in telegram.calls[0]


def test_user_trade_watch_state_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "watch-state.json"
    state = UserTradeWatchState(latest_timestamp=123, latest_trade_keys=("trade-a", "trade-b"))

    save_user_trade_watch_state(path, state)
    restored_state, hydrated = load_user_trade_watch_state(path)

    assert hydrated is True
    assert restored_state == state
