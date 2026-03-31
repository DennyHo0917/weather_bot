from __future__ import annotations

from typing import Any

import httpx


class GammaClientAdapter:
    def __init__(
        self,
        host: str,
        timeout_s: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._host = host.rstrip("/")
        self._client = http_client or httpx.Client(base_url=self._host, timeout=timeout_s)

    def list_events(self, *, active_only: bool = True, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        response = self._client.get(
            "/events",
            params={
                "active": str(active_only).lower(),
                "closed": "false",
                "order": "id",
                "ascending": "false",
                "limit": limit,
                "offset": offset,
            },
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise TypeError("Gamma /events must return a list payload")
        return payload

    def get_event(self, event_id: str) -> dict[str, Any]:
        response = self._client.get(f"/events/{event_id}")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("Gamma /events/{id} must return an object payload")
        return payload

    def list_markets(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        active_only: bool | None = None,
        closed: bool | None = None,
        clob_token_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
        }
        if active_only is not None:
            params["active"] = str(active_only).lower()
        if closed is not None:
            params["closed"] = str(closed).lower()
        if clob_token_ids:
            params["clob_token_ids"] = ",".join(str(token_id) for token_id in clob_token_ids)

        response = self._client.get("/markets", params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise TypeError("Gamma /markets must return a list payload")
        return payload

    def list_markets_for_event(self, event_id: str) -> list[dict[str, Any]]:
        payload = self.get_event(event_id)
        markets = payload.get("markets") or []
        if not isinstance(markets, list):
            raise TypeError("Gamma event markets payload must be a list")
        return markets

    def get_market(self, market_id: str) -> dict[str, Any]:
        response = self._client.get(f"/markets/{market_id}")
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("Gamma /markets/{id} must return an object payload")
        return payload

    def public_search(
        self,
        *,
        query: str,
        events_status: str = "active",
        limit_per_type: int = 25,
        page: int = 1,
        keep_closed_markets: int = 0,
        search_tags: bool = False,
        search_profiles: bool = False,
        optimized: bool = False,
    ) -> dict[str, Any]:
        response = self._client.get(
            "/public-search",
            params={
                "q": query,
                "events_status": events_status,
                "limit_per_type": limit_per_type,
                "page": page,
                "keep_closed_markets": keep_closed_markets,
                "search_tags": str(search_tags).lower(),
                "search_profiles": str(search_profiles).lower(),
                "optimized": str(optimized).lower(),
            },
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("Gamma /public-search must return an object payload")
        return payload
