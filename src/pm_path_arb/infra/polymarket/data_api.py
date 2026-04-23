from __future__ import annotations

from typing import Any

import httpx


def _normalize_bool(value: bool | None) -> str | None:
    if value is None:
        return None
    return str(value).lower()


class PolymarketDataApiClientAdapter:
    def __init__(
        self,
        host: str,
        timeout_s: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._host = host.rstrip("/")
        self._client = http_client or httpx.Client(base_url=self._host, timeout=timeout_s)

    def get_positions(
        self,
        *,
        user: str,
        market_id: str | None = None,
        event_id: str | None = None,
        title: str | None = None,
        size_threshold: float | None = 1.0,
        redeemable: bool | None = None,
        mergeable: bool | None = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: str = "TOKENS",
        sort_direction: str = "DESC",
    ) -> list[dict[str, Any]]:
        return self._get_list(
            "/positions",
            params=self._build_position_params(
                user=user,
                market_id=market_id,
                event_id=event_id,
                title=title,
                size_threshold=size_threshold,
                redeemable=redeemable,
                mergeable=mergeable,
                limit=limit,
                offset=offset,
                sort_by=sort_by,
                sort_direction=sort_direction,
            ),
        )

    def get_closed_positions(
        self,
        *,
        user: str,
        market_id: str | None = None,
        event_id: str | None = None,
        title: str | None = None,
        size_threshold: float | None = 1.0,
        redeemable: bool | None = None,
        mergeable: bool | None = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: str = "TOKENS",
        sort_direction: str = "DESC",
    ) -> list[dict[str, Any]]:
        # The official closed-positions endpoint currently accepts only `user`.
        # Additional filters must be applied client-side after retrieval.
        return self._get_list("/closed-positions", params={"user": user})

    def get_activity(
        self,
        *,
        user: str,
        market_id: str | None = None,
        event_id: str | None = None,
        activity_type: str | None = None,
        side: str | None = None,
        limit: int = 100,
        offset: int = 0,
        start_ts: int | None = None,
        end_ts: int | None = None,
        sort_by: str = "TIMESTAMP",
        sort_direction: str = "DESC",
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "user": user,
            "limit": limit,
            "offset": offset,
            "sortBy": sort_by,
            "sortDirection": sort_direction,
        }
        if market_id:
            params["market"] = market_id
        if event_id:
            params["eventId"] = event_id
        if activity_type:
            params["type"] = activity_type
        if side:
            params["side"] = side
        if start_ts is not None:
            params["startTs"] = start_ts
        if end_ts is not None:
            params["endTs"] = end_ts
        return self._get_list("/activity", params=params)

    def get_trades(
        self,
        *,
        user: str | None = None,
        market_id: str | None = None,
        event_id: str | None = None,
        side: str | None = None,
        taker_only: bool | None = None,
        filter_type: str | None = None,
        filter_amount: float | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
        }
        if taker_only is not None:
            params["takerOnly"] = _normalize_bool(taker_only)
        if filter_type:
            params["filterType"] = filter_type
        if filter_amount is not None:
            params["filterAmount"] = filter_amount
        if market_id:
            params["market"] = market_id
        if event_id:
            params["eventId"] = event_id
        if user:
            params["user"] = user
        if side:
            params["side"] = side
        return self._get_list("/trades", params=params)

    def get_value(self, *, user: str) -> list[dict[str, Any]]:
        return self._get_list("/value", params={"user": user})

    def _build_position_params(
        self,
        *,
        user: str,
        market_id: str | None,
        event_id: str | None,
        title: str | None,
        size_threshold: float | None,
        redeemable: bool | None,
        mergeable: bool | None,
        limit: int,
        offset: int,
        sort_by: str,
        sort_direction: str,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "user": user,
            "limit": limit,
            "offset": offset,
            "sortBy": sort_by,
            "sortDirection": sort_direction,
        }
        if market_id:
            params["market"] = market_id
        if event_id:
            params["eventId"] = event_id
        if title:
            params["title"] = title
        if size_threshold is not None:
            params["sizeThreshold"] = size_threshold
        if redeemable is not None:
            params["redeemable"] = _normalize_bool(redeemable)
        if mergeable is not None:
            params["mergeable"] = _normalize_bool(mergeable)
        return params

    def _get_list(self, path: str, *, params: dict[str, Any]) -> list[dict[str, Any]]:
        response = self._client.get(path, params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise TypeError(f"Data API {path} must return a list payload")
        return payload
