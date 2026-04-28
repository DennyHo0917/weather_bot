from __future__ import annotations

import httpx


class ClobPublicClientAdapter:
    def __init__(self, host: str, timeout_s: float = 10.0) -> None:
        self._host = host.rstrip("/")
        self._client = httpx.Client(base_url=self._host, timeout=timeout_s)

    def get_orderbook(self, token_id: str) -> dict:
        response = self._client.get("/book", params={"token_id": token_id})
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("CLOB /book must return an object payload")
        return payload

    def get_orderbooks(self, token_ids: list[str]) -> list[dict]:
        if not token_ids:
            return []
        response = self._client.post(
            "/books",
            json=[{"token_id": token_id} for token_id in token_ids],
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise TypeError("CLOB /books must return a list payload")
        return payload

    def get_last_trade_price(self, token_id: str) -> dict:
        response = self._client.get("/last-trade-price", params={"token_id": token_id})
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("CLOB /last-trade-price must return an object payload")
        return payload

    def get_clob_market_info(self, condition_id: str) -> dict:
        response = self._client.get(f"/clob-markets/{condition_id}")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("CLOB /clob-markets/{condition_id} must return an object payload")
        return payload

    def get_fee_rate(self, token_id: str) -> dict:
        response = self._client.get("/fee-rate", params={"token_id": token_id})
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("CLOB /fee-rate must return an object payload")
        return payload
