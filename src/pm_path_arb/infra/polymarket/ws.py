from __future__ import annotations

import json
from typing import Any


class PolymarketMarketWsAdapter:
    def __init__(
        self,
        websocket_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market",
        *,
        custom_feature_enabled: bool = True,
    ) -> None:
        self._websocket_url = websocket_url
        self._custom_feature_enabled = custom_feature_enabled
        self._connection = None

    def connect(self) -> None:
        from websockets.sync.client import connect

        self._connection = connect(self._websocket_url, open_timeout=10, close_timeout=5)

    def subscribe_orderbooks(self, token_ids: list[str]) -> None:
        if self._connection is None:
            raise RuntimeError("websocket connection is not established")
        self._connection.send(
            json.dumps(
                {
                    "assets_ids": token_ids,
                    "type": "market",
                    "custom_feature_enabled": self._custom_feature_enabled,
                }
            )
        )

    def subscribe_more(self, token_ids: list[str]) -> None:
        if self._connection is None:
            raise RuntimeError("websocket connection is not established")
        self._connection.send(
            json.dumps(
                {
                    "assets_ids": token_ids,
                    "operation": "subscribe",
                    "custom_feature_enabled": self._custom_feature_enabled,
                }
            )
        )

    def unsubscribe(self, token_ids: list[str]) -> None:
        if self._connection is None:
            raise RuntimeError("websocket connection is not established")
        self._connection.send(
            json.dumps(
                {
                    "assets_ids": token_ids,
                    "operation": "unsubscribe",
                    "custom_feature_enabled": self._custom_feature_enabled,
                }
            )
        )

    def poll_messages(self, max_messages: int = 50, timeout_s: float = 0.1) -> list[dict[str, Any]]:
        if self._connection is None:
            raise RuntimeError("websocket connection is not established")
        messages: list[dict[str, Any]] = []
        for _ in range(max_messages):
            try:
                raw = self._connection.recv(timeout=timeout_s)
            except TimeoutError:
                break
            if raw == "PONG":
                continue
            decoded = json.loads(raw)
            if isinstance(decoded, dict):
                messages.append(decoded)
            elif isinstance(decoded, list):
                messages.extend([item for item in decoded if isinstance(item, dict)])
        return messages

    def ping(self) -> None:
        if self._connection is None:
            raise RuntimeError("websocket connection is not established")
        self._connection.send("PING")

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

