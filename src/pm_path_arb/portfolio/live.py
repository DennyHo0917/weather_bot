from __future__ import annotations

from typing import Any

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.security import WalletContext
from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import SignatureType
from pm_path_arb.domain.entities.live_portfolio import (
    LiveActivitySnapshot,
    LivePortfolioReconciliationReport,
    LivePortfolioSnapshot,
    LivePositionSnapshot,
)
from pm_path_arb.infra.polymarket.parsing import parse_datetime, parse_decimal


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value in (None, ""):
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    return text in {"1", "true", "yes"}


def _string_or_none(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text or None


def _normalize_list_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    raise TypeError("portfolio payload must be a list or {data: [...]} object")


def _extract_order_market(order: dict[str, Any]) -> str | None:
    for key in ("market", "conditionId", "condition_id", "market_id"):
        value = _string_or_none(order.get(key))
        if value is not None:
            return value
    return None


def _extract_order_owner(order: dict[str, Any]) -> str | None:
    for key in ("owner", "maker_address", "maker", "proxyWallet", "user"):
        value = _string_or_none(order.get(key))
        if value is not None:
            return value
    return None


def _filter_position_payload(
    payload: list[dict[str, Any]],
    *,
    market_id: str | None = None,
    event_id: str | None = None,
) -> list[dict[str, Any]]:
    filtered = payload
    if market_id is not None:
        market_key = market_id.lower()
        filtered = [
            item
            for item in filtered
            if _string_or_none(item.get("conditionId")) is not None
            and _string_or_none(item.get("conditionId")).lower() == market_key
        ]
    if event_id is not None:
        event_key = event_id.lower()
        filtered = [
            item
            for item in filtered
            if _string_or_none(item.get("eventId")) is not None
            and _string_or_none(item.get("eventId")).lower() == event_key
        ]
    return filtered


class LivePortfolioService:
    def __init__(
        self,
        *,
        wallet_context: WalletContext,
        data_api_client: Any,
        trading_client: Any,
    ) -> None:
        if wallet_context.signature_type != SignatureType.PROXY_WALLET:
            raise ConfigurationError("live portfolio service requires signature_type=2")
        if not wallet_context.funder_address:
            raise ConfigurationError("live portfolio service requires funder_address")

        self._wallet_context = wallet_context
        self._data_api_client = data_api_client
        self._trading_client = trading_client

    @property
    def funder_address(self) -> str:
        return str(self._wallet_context.funder_address)

    @property
    def trading_client(self) -> Any:
        return self._trading_client

    def snapshot(
        self,
        *,
        include_closed_positions: bool = False,
        include_activity: bool = False,
        market_id: str | None = None,
        event_id: str | None = None,
        activity_type: str | None = None,
        size_threshold: float | None = 1.0,
        limit: int = 100,
        offset: int = 0,
    ) -> LivePortfolioSnapshot:
        positions_payload = self._data_api_client.get_positions(
            user=self.funder_address,
            market_id=market_id,
            event_id=event_id,
            size_threshold=size_threshold,
            limit=limit,
            offset=offset,
        )
        value_payload = self._data_api_client.get_value(user=self.funder_address)
        api_credentials_loaded = self._trading_client.load_api_credentials() is not None

        closed_positions_payload: list[dict[str, Any]] = []
        if include_closed_positions:
            closed_positions_payload = _filter_position_payload(
                self._data_api_client.get_closed_positions(
                    user=self.funder_address,
                    size_threshold=size_threshold,
                ),
                market_id=market_id,
                event_id=event_id,
            )

        activity_payload: list[dict[str, Any]] = []
        if include_activity:
            activity_payload = self._data_api_client.get_activity(
                user=self.funder_address,
                market_id=market_id,
                event_id=event_id,
                activity_type=activity_type,
                limit=limit,
                offset=offset,
            )

        open_orders: list[dict[str, Any]] = []
        if api_credentials_loaded:
            open_orders = _normalize_list_payload(
                self._trading_client.get_open_orders(market_id=market_id)
            )

        return LivePortfolioSnapshot(
            funder_address=self.funder_address,
            api_credentials_loaded=api_credentials_loaded,
            total_value_usd=self._extract_total_value(value_payload),
            current_positions=[self._map_position(item) for item in positions_payload],
            closed_positions=[self._map_position(item) for item in closed_positions_payload],
            recent_activity=[self._map_activity(item) for item in activity_payload],
            open_orders=open_orders,
            generated_at=utc_now(),
        )

    def reconcile(
        self,
        *,
        include_closed_positions: bool = False,
        include_activity: bool = True,
        market_id: str | None = None,
        event_id: str | None = None,
        activity_type: str | None = None,
        size_threshold: float | None = 1.0,
        limit: int = 100,
        offset: int = 0,
    ) -> LivePortfolioReconciliationReport:
        snapshot = self.snapshot(
            include_closed_positions=include_closed_positions,
            include_activity=include_activity,
            market_id=market_id,
            event_id=event_id,
            activity_type=activity_type,
            size_threshold=size_threshold,
            limit=limit,
            offset=offset,
        )

        funder = self.funder_address.lower()
        position_proxy_wallet_mismatches = sum(
            1
            for item in snapshot.current_positions
            if item.proxy_wallet is not None and item.proxy_wallet.lower() != funder
        )
        activity_proxy_wallet_mismatches = sum(
            1
            for item in snapshot.recent_activity
            if item.proxy_wallet is not None and item.proxy_wallet.lower() != funder
        )
        order_owner_mismatches = sum(
            1
            for order in snapshot.open_orders
            for owner in [_extract_order_owner(order)]
            if owner is not None and owner.lower() != funder
        )

        position_condition_ids = {
            item.condition_id for item in snapshot.current_positions if item.condition_id is not None
        }
        open_order_markets = {
            market for order in snapshot.open_orders for market in [_extract_order_market(order)] if market is not None
        }

        warnings: list[str] = []
        if not snapshot.api_credentials_loaded:
            warnings.append("authenticated CLOB API credentials not loaded; open orders omitted from reconciliation")
        if position_proxy_wallet_mismatches:
            warnings.append("Data API current positions returned proxyWallet values that do not match funder_address")
        if activity_proxy_wallet_mismatches:
            warnings.append("Data API activity returned proxyWallet values that do not match funder_address")
        if order_owner_mismatches:
            warnings.append("CLOB open orders returned owner-like fields that do not match funder_address")

        return LivePortfolioReconciliationReport(
            funder_address=snapshot.funder_address,
            api_credentials_loaded=snapshot.api_credentials_loaded,
            total_value_usd=snapshot.total_value_usd,
            current_position_count=len(snapshot.current_positions),
            closed_position_count=len(snapshot.closed_positions),
            activity_count=len(snapshot.recent_activity),
            open_order_count=len(snapshot.open_orders),
            position_proxy_wallet_mismatches=position_proxy_wallet_mismatches,
            activity_proxy_wallet_mismatches=activity_proxy_wallet_mismatches,
            order_owner_mismatches=order_owner_mismatches,
            position_condition_ids_without_open_orders=sorted(position_condition_ids - open_order_markets),
            open_order_markets_without_positions=sorted(open_order_markets - position_condition_ids),
            warnings=warnings,
            generated_at=utc_now(),
        )

    @staticmethod
    def _extract_total_value(payload: list[dict[str, Any]]) -> Any:
        if not payload:
            return None
        first = payload[0]
        if not isinstance(first, dict):
            return None
        value = first.get("value")
        if value in (None, ""):
            return None
        return parse_decimal(value)

    @staticmethod
    def _map_position(payload: dict[str, Any]) -> LivePositionSnapshot:
        return LivePositionSnapshot(
            proxy_wallet=_string_or_none(payload.get("proxyWallet")),
            asset=_string_or_none(payload.get("asset")),
            event_id=_string_or_none(payload.get("eventId")),
            condition_id=_string_or_none(payload.get("conditionId")),
            size=parse_decimal(payload.get("size")),
            avg_price=(parse_decimal(payload.get("avgPrice")) if payload.get("avgPrice") not in (None, "") else None),
            initial_value=(
                parse_decimal(payload.get("initialValue"))
                if payload.get("initialValue") not in (None, "")
                else None
            ),
            current_value=(
                parse_decimal(payload.get("currentValue"))
                if payload.get("currentValue") not in (None, "")
                else None
            ),
            cash_pnl=(parse_decimal(payload.get("cashPnl")) if payload.get("cashPnl") not in (None, "") else None),
            percent_pnl=(
                parse_decimal(payload.get("percentPnl"))
                if payload.get("percentPnl") not in (None, "")
                else None
            ),
            total_bought=(
                parse_decimal(payload.get("totalBought"))
                if payload.get("totalBought") not in (None, "")
                else None
            ),
            realized_pnl=(
                parse_decimal(payload.get("realizedPnl"))
                if payload.get("realizedPnl") not in (None, "")
                else None
            ),
            percent_realized_pnl=(
                parse_decimal(payload.get("percentRealizedPnl"))
                if payload.get("percentRealizedPnl") not in (None, "")
                else None
            ),
            cur_price=(parse_decimal(payload.get("curPrice")) if payload.get("curPrice") not in (None, "") else None),
            redeemable=_parse_bool(payload.get("redeemable")),
            mergeable=_parse_bool(payload.get("mergeable")),
            title=_string_or_none(payload.get("title")),
            slug=_string_or_none(payload.get("slug")),
            event_slug=_string_or_none(payload.get("eventSlug")),
            outcome=_string_or_none(payload.get("outcome")),
            outcome_index=(
                int(payload["outcomeIndex"]) if payload.get("outcomeIndex") not in (None, "") else None
            ),
            opposite_outcome=_string_or_none(payload.get("oppositeOutcome")),
            opposite_asset=_string_or_none(payload.get("oppositeAsset")),
            end_time=parse_datetime(payload.get("endDate")),
            negative_risk=_parse_bool(payload.get("negativeRisk")),
        )

    @staticmethod
    def _map_activity(payload: dict[str, Any]) -> LiveActivitySnapshot:
        activity_type = _string_or_none(payload.get("type")) or _string_or_none(payload.get("activityType"))
        return LiveActivitySnapshot(
            activity_id=_string_or_none(payload.get("id")),
            proxy_wallet=_string_or_none(payload.get("proxyWallet")),
            activity_type=activity_type,
            side=_string_or_none(payload.get("side")),
            condition_id=_string_or_none(payload.get("conditionId")),
            asset=_string_or_none(payload.get("asset")),
            outcome=_string_or_none(payload.get("outcome")),
            size=(parse_decimal(payload.get("size")) if payload.get("size") not in (None, "") else None),
            usdc_size=(
                parse_decimal(payload.get("usdcSize"))
                if payload.get("usdcSize") not in (None, "")
                else None
            ),
            price=(parse_decimal(payload.get("price")) if payload.get("price") not in (None, "") else None),
            transaction_hash=_string_or_none(payload.get("transactionHash")),
            title=_string_or_none(payload.get("title")),
            slug=_string_or_none(payload.get("slug")),
            timestamp=parse_datetime(payload.get("timestamp")),
            negative_risk=_parse_bool(payload.get("negativeRisk")),
        )
